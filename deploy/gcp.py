"""Idempotent setup for this service's separately approved Google Cloud project."""
import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess
import io
import tarfile
import tempfile
import re
import sys
import time

import httpx

PROJECT = 'pdf-to-pptx-261103-7ec3'
ACCOUNT = 'ethan@cashew.ai'
REGION = 'europe-west1'
ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT/'.quality/deployment'


def cloud(*args, data=None, format='json'):
    result = subprocess.run([os.environ.get('GCLOUD', 'gcloud'), *args, '--project='+PROJECT, '--account='+ACCOUNT,
                             '--quiet', '--format='+format], input=data, capture_output=True, text=True)
    if result.returncode:
        # Commands never contain secret values; secret payloads use stdin only.
        raise RuntimeError(result.stderr.strip())
    return json.loads(result.stdout) if result.stdout.strip() else None


def ensure(describe, create):
    try:
        return cloud(*describe)
    except RuntimeError as error:
        if any(mark in str(error).lower() for mark in ('permission', 'reauthentication', 'unauthenticated')):
            raise
        if not any(mark in str(error).lower() for mark in ('not_found', 'not found', 'does not exist', 'notfound', 'not_found')):
            raise
    return cloud(*create)


def identity(name):
    email=name+'@'+PROJECT+'.iam.gserviceaccount.com'
    ensure(['iam','service-accounts','describe',email], ['iam','service-accounts','create',name])
    return email


def role(member, name):
    cloud('projects','add-iam-policy-binding',PROJECT,'--member=serviceAccount:'+member,
          '--role='+name,'--condition=None')


def ensure_secret(name, api):
    ensure(['secrets','describe',name], ['secrets','create',name,'--replication-policy=automatic'])
    versions=cloud('secrets','versions','list',name,'--filter=state=ENABLED','--sort-by=~createTime','--limit=1')
    if not versions:
        cloud('secrets','versions','add',name,'--data-file=-',data=secrets.token_hex(32))
        versions=cloud('secrets','versions','list',name,'--filter=state=ENABLED','--sort-by=~createTime','--limit=1')
    if not versions:
        raise RuntimeError('Secret initialization did not produce an enabled version.')
    cloud('secrets','add-iam-policy-binding',name,'--member=serviceAccount:'+api,'--role=roles/secretmanager.secretAccessor')
    return versions[0]['name'].rsplit('/',1)[-1]


def prepare():
    project=cloud('projects','describe',PROJECT)
    assert project['projectNumber']=='497674931375', 'Unexpected project identity'
    accepted_org_risk = False
    if project.get('parent'):
        if os.environ.get('ACCEPT_INHERITED_ORG_RISK') != '1':
            raise RuntimeError('Inherited organization logging/IAM must be inspected before release. '
                               'If the owner accepts that risk, rerun with ACCEPT_INHERITED_ORG_RISK=1.')
        accepted_org_risk = True
        print('WARNING: owner accepted un-inspected inherited organization logging/IAM (parent '
              + project['parent']['type'] + '/' + str(project['parent']['id']) + ').')
    accounts=cloud('billing','accounts','list','--filter=open=true')
    if not cloud('billing','projects','describe',PROJECT)['billingEnabled']:
        if len(accounts)!=1:
            raise RuntimeError('Choose a billing account; multiple accounts are available.')
        cloud('billing','projects','link',PROJECT,'--billing-account='+accounts[0]['name'].split('/')[-1])
    apis=['run','firestore','storage','cloudtasks','cloudscheduler','secretmanager','artifactregistry','cloudbuild','iamcredentials','logging','monitoring','drive']
    cloud('services','enable',*[name+'.googleapis.com' for name in apis])
    ensure(['firestore','databases','describe','--database=(default)'],
           ['firestore','databases','create','--database=(default)','--location='+REGION,'--type=firestore-native'])
    api,worker,invoker,reader,scheduler,builder,drive_reader=[identity('pptx-'+name) for name in ('api','worker','task','reader','scheduler','build','drive-reader')]
    for suffix in ('results','build'):
        bucket='gs://'+PROJECT+'-'+suffix
        ensure(['storage','buckets','describe',bucket],
               ['storage','buckets','create',bucket,'--location='+REGION,'--uniform-bucket-level-access',
                '--public-access-prevention','--soft-delete-duration=0'])
        cloud('storage','buckets','update',bucket,'--no-versioning','--soft-delete-duration=0')
    lifecycle=EVIDENCE/'lifecycle.json'
    lifecycle.write_text(json.dumps({'rule':[{'action':{'type':'Delete'},'condition':{'age':8}}]}))
    cloud('storage','buckets','update','gs://'+PROJECT+'-results','--lifecycle-file='+str(lifecycle))
    cloud('storage','buckets','add-iam-policy-binding','gs://'+PROJECT+'-results',
          '--member=serviceAccount:'+api,'--role=roles/storage.objectUser','--condition=None')
    for name,permissions in [('pptxSigner','iam.serviceAccounts.signBlob'),('pptxFinalReader','storage.objects.get')]:
        ensure(['iam','roles','describe',name], ['iam','roles','create',name,'--title='+name,'--permissions='+permissions,'--stage=GA'])
    cloud('iam','service-accounts','add-iam-policy-binding',reader,
          '--member=serviceAccount:'+api,'--role=projects/'+PROJECT+'/roles/pptxSigner')
    condition="expression=resource.name.startsWith('projects/_/buckets/"+PROJECT+"-results/objects/final/'),title=final_objects_only"
    cloud('storage','buckets','add-iam-policy-binding','gs://'+PROJECT+'-results',
          '--member=serviceAccount:'+reader,'--role=projects/'+PROJECT+'/roles/pptxFinalReader','--condition='+condition)
    input_condition="expression=resource.name.startsWith('projects/_/buckets/"+PROJECT+"-results/objects/inputs/'),title=input_objects_only"
    cloud('storage','buckets','add-iam-policy-binding','gs://'+PROJECT+'-results',
          '--member=serviceAccount:'+reader,'--role=projects/'+PROJECT+'/roles/pptxFinalReader','--condition='+input_condition)
    cloud('iam','service-accounts','add-iam-policy-binding',drive_reader,
          '--member=serviceAccount:'+api,'--role=roles/iam.serviceAccountTokenCreator')
    role(api,'roles/datastore.user');role(api,'roles/cloudtasks.enqueuer')
    cloud('iam','service-accounts','add-iam-policy-binding',invoker,
          '--member=serviceAccount:'+api,'--role=roles/iam.serviceAccountUser')
    ensure(['tasks','queues','describe','convert','--location='+REGION],
           ['tasks','queues','create','convert','--location='+REGION])
    cloud('tasks','queues','update','convert','--location='+REGION,'--max-concurrent-dispatches=2',
          '--max-dispatches-per-second=5','--max-attempts=100','--max-retry-duration=1800s',
          '--min-backoff=30s','--max-backoff=300s','--log-sampling-ratio=0')
    ensure(['artifacts','repositories','describe','pptx','--location='+REGION],
           ['artifacts','repositories','create','pptx','--location='+REGION,'--repository-format=docker'])
    cloud('artifacts','repositories','add-iam-policy-binding','pptx','--location='+REGION,
          '--member=serviceAccount:'+builder,'--role=roles/artifactregistry.writer')
    cloud('storage','buckets','add-iam-policy-binding','gs://'+PROJECT+'-build',
          '--member=serviceAccount:'+builder,'--role=roles/storage.objectViewer','--condition=None')
    role(builder,'roles/logging.logWriter')
    secret_versions={name:ensure_secret(name,api) for name in ('pptx-api-token','pptx-link-key')}
    # Query credentials on compatibility download routes must not be retained or
    # exported by project sinks. Direct Storage links avoid this request path.
    sinks=cloud('logging','sinks','list')
    if any(sink['name'] not in ('_Default','_Required') for sink in sinks):
        raise RuntimeError('Review additional log exports before configuring this service.')
    iam=cloud('projects','get-iam-policy',PROJECT)
    if iam.get('auditConfigs'):
        raise RuntimeError('Review existing audit logging before signed downloads are enabled.')
    sink=cloud('logging','sinks','describe','_Default')
    flag='--update-exclusion=' if any(e['name']=='pptx-request-privacy' for e in sink.get('exclusions',[])) else '--add-exclusion='
    cloud('logging','sinks','update','_Default',flag+'name=pptx-request-privacy,filter=resource.type="cloud_run_revision" AND log_id("run.googleapis.com/requests")')
    state={'project':PROJECT,'region':REGION,'api':api,'worker':worker,'invoker':invoker,
           'reader':reader,'scheduler':scheduler,'builder':builder,'drive_reader':drive_reader,
           'secret_versions':secret_versions,'accepted_inherited_org_risk':accepted_org_risk}
    (EVIDENCE/'cloud-resources.json').write_text(json.dumps(state,indent=2)+'\n')
    print('Prepared isolated service resources. Worker identity was granted no roles.')


def build():
    if subprocess.check_output(['git','status','--porcelain','--untracked-files=all'],cwd=ROOT,text=True).strip():
        raise RuntimeError('Commit the source before building. Dirty builds are refused.')
    revision=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    tag=REGION+'-docker.pkg.dev/'+PROJECT+'/pptx/service:'+revision
    config=EVIDENCE/'build.json'
    config.write_text(json.dumps({'steps':[{'name':'gcr.io/cloud-builders/docker','args':['build','-t',tag,
          '--build-arg','SOURCE_REVISION='+revision,'.']}], 'images':[tag],
          'serviceAccount':'projects/'+PROJECT+'/serviceAccounts/pptx-build@'+PROJECT+'.iam.gserviceaccount.com',
          'options':{'logging':'CLOUD_LOGGING_ONLY'}}))
    archive=subprocess.check_output(['git','archive',revision],cwd=ROOT)
    with tempfile.TemporaryDirectory(prefix='pptx-source-') as directory:
        with tarfile.open(fileobj=io.BytesIO(archive)) as source:
            source.extractall(directory,filter='data')
        result=cloud('builds','submit',directory,'--config='+str(config),'--region='+REGION,
                     '--gcs-source-staging-dir=gs://'+PROJECT+'-build/source')
    digest=result['results']['images'][0]['digest']
    if not digest.startswith('sha256:') or len(digest)!=71:
        raise RuntimeError('Build did not return an image digest.')
    image=tag.rsplit(':',1)[0]+'@'+digest
    (EVIDENCE/'build-result.json').write_text(json.dumps(result,indent=2)+'\n')
    (EVIDENCE/'image.json').write_text(json.dumps({'image':image,'revision':revision},indent=2)+'\n')
    print('Built pinned image for source '+revision)


API = 'pdf-to-pptx-api'
WORKER = 'pdf-to-pptx-worker'
SOURCE = 'https://github.com/EthanDev/pdf-to-pptx'


def forward_guard():
    if os.environ.get('FORWARD_ONLY_POLICY_UPGRADE') != '1':
        raise RuntimeError('deployment safety gate: set FORWARD_ONLY_POLICY_UPGRADE=1 only for the reviewed forward-only upgrade; clients must not request Poppins before release.')


def private_value(*args):
    result = subprocess.run([os.environ.get('GCLOUD', 'gcloud'), *args, '--project='+PROJECT,
                             '--account='+ACCOUNT, '--quiet'], capture_output=True, text=True)
    if result.returncode or not result.stdout.strip():
        raise RuntimeError('Owner authorization or secret access failed; private details withheld.')
    return result.stdout.strip()


def firestore_db():
    from google.cloud import firestore
    from google.oauth2.credentials import Credentials
    return firestore.Client(project=PROJECT, credentials=Credentials(token=private_value('auth', 'print-access-token')))


def check_idle_records(counters, jobs, attempts):
    if not counters or any(type(counters.get(k)) is not int or counters[k] != 0 for k in ('active', 'running', 'reserved')):
        raise RuntimeError('Outstanding or unknown job counters; stop and drain normally.')
    for job in jobs:
        if not job or job.get('state') not in ('done', 'failed', 'expired') or job.get('cleanup_pending') is not False:
            raise RuntimeError('Outstanding jobs or cleanup; stop and drain normally.')
    for attempt in attempts:
        if (not attempt or attempt.get('phase') not in ('published', 'fenced')
                or attempt.get('released') is not True or attempt.get('running_released') is not True
                or attempt.get('stage_fenced') is not True
                or (attempt['phase'] == 'fenced' and attempt.get('final_fenced') is not True)):
            raise RuntimeError('Outstanding attempts; stop and drain normally.')


def assert_idle():
    db = firestore_db()
    # Select only control metadata, never PDF URLs, credentials, reports or text.
    counters = db.document('meta/counters').get(timeout=30).to_dict()
    jobs = (s.to_dict() for s in db.collection('jobs').select(['state', 'cleanup_pending']).stream(timeout=30))
    attempts = (s.to_dict() for s in db.collection('attempts').select(
        ['phase', 'released', 'running_released', 'stage_fenced', 'final_fenced']).stream(timeout=30))
    check_idle_records(counters, jobs, attempts)


def queue_state():
    result = cloud('tasks', 'queues', 'describe', 'convert', '--location='+REGION)
    if not isinstance(result, dict) or result.get('state') not in ('RUNNING', 'PAUSED'):
        raise RuntimeError('Unknown queue state.')
    return result['state']


def empty_queue():
    tasks = cloud('tasks', 'list', '--queue=convert', '--location='+REGION, format='json(name)')
    if not isinstance(tasks, list) or tasks:
        raise RuntimeError('Queue is not verified empty; no tasks will be deleted.')


def describe(name):
    return cloud('run', 'services', 'describe', name, '--region='+REGION)


def ready(resource):
    if not isinstance(resource, dict) or not any(c.get('type') == 'Ready' and c.get('status') == 'True'
                                               for c in resource.get('status', {}).get('conditions', [])):
        raise RuntimeError('Cloud Run resource is not Ready.')
    generation = resource.get('metadata', {}).get('generation')
    if generation is not None and str(resource.get('status', {}).get('observedGeneration')) != str(generation):
        raise RuntimeError('Cloud Run status has not observed the current generation.')


def environment(resource):
    values = resource['spec']['template']['spec']['containers'][0].get('env', [])
    if len({e['name'] for e in values}) != len(values):
        raise RuntimeError('Duplicate environment keys.')
    return {e['name']: e for e in values}


def value(resource, key):
    return environment(resource).get(key, {}).get('value')


def route(resource, expected_url=None, expected_revision=None):
    ready(resource)
    for traffic in (resource.get('spec', {}).get('traffic', []), resource['status'].get('traffic', [])):
        if not isinstance(traffic, list) or any(t.get('tag') for t in traffic):
            raise RuntimeError('Revision tags are not permitted during this upgrade.')
    traffic = resource['status'].get('traffic', [])
    if len(traffic) != 1 or traffic[0].get('percent') != 100 or not traffic[0].get('revisionName'):
        raise RuntimeError('Exactly one observed 100-percent traffic target is required.')
    revision = traffic[0]['revisionName']
    if expected_revision and revision != expected_revision:
        raise RuntimeError('Unexpected live revision.')
    url = resource['status'].get('url', '')
    if not re.fullmatch(r'https://[a-z0-9-]+\.a\.run\.app|https://[a-z0-9-]+\.run\.app', url):
        raise RuntimeError('Expected a stable Cloud Run service URL.')
    if expected_url and url != expected_url:
        raise RuntimeError('Service URL changed.')
    return revision


def verify_release(descriptor):
    revision, image = descriptor.get('revision', ''), descriptor.get('image', '')
    if not re.fullmatch(r'[0-9a-f]{40}', revision) or not re.fullmatch(r'[^\s@]+@sha256:[0-9a-f]{64}', image):
        raise RuntimeError('Source commit and immutable image digest are required.')
    if subprocess.check_output(['git', 'status', '--porcelain', '--untracked-files=all'], cwd=ROOT, text=True).strip():
        raise RuntimeError('Commit the verified source; dirty deployments are refused.')
    if subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip() != revision:
        raise RuntimeError('Image descriptor does not match the source checkout.')
    with httpx.Client(timeout=30, trust_env=False, follow_redirects=False) as http:
        response = http.get('https://api.github.com/repos/EthanDev/pdf-to-pptx/commits/'+revision)
        if response.status_code != 200 or response.json().get('sha') != revision:
            raise RuntimeError('The exact source commit must be publicly available before deployment.')


def verify_revision(name, revision, descriptor, changes, previous):
    resource = describe(name)
    route(resource, previous['status']['url'], revision)
    actual = cloud('run', 'revisions', 'describe', revision, '--region='+REGION)
    ready(actual)
    if actual.get('status', {}).get('imageDigest') != descriptor['image']:
        raise RuntimeError('Live revision image does not match the pinned digest.')
    expected = environment(previous) | {k: {'name': k, 'value': v} for k, v in changes.items()}
    if environment(resource) != expected or {e['name']: e for e in actual['spec']['containers'][0].get('env', [])} != expected:
        raise RuntimeError('Live environment or secret references changed unexpectedly.')
    if resource['spec']['template']['spec'].get('serviceAccountName') != previous['spec']['template']['spec'].get('serviceAccountName'):
        raise RuntimeError('Runtime identity changed unexpectedly.')
    return resource


def rollout(name, descriptor, changes, previous):
    cloud('run', 'deploy', name, '--region='+REGION, '--image='+descriptor['image'], '--no-traffic',
          '--update-env-vars='+','.join(k+'='+v for k, v in changes.items()))
    staged = describe(name)
    # No-traffic deployment must not alter existing service routing or tags.
    route(staged, previous['status']['url'], route(previous))
    revision = staged['status'].get('latestCreatedRevisionName')
    # A no-traffic revision can be Ready while the service keeps reporting the
    # routed revision as latestReady, so judge readiness on the revision itself.
    if not revision or revision == route(previous):
        raise RuntimeError('No new staged revision was created.')
    actual = cloud('run', 'revisions', 'describe', revision, '--region='+REGION)
    ready(actual)
    if actual.get('status', {}).get('imageDigest') != descriptor['image']:
        raise RuntimeError('Staged image does not match the pinned digest.')
    expected = environment(previous) | {k: {'name': k, 'value': v} for k, v in changes.items()}
    if {e['name']: e for e in actual['spec']['containers'][0].get('env', [])} != expected:
        raise RuntimeError('Staged environment does not match expected preserved settings.')
    cloud('run', 'services', 'update-traffic', name, '--region='+REGION, '--to-revisions='+revision+'=100')
    verify_revision(name, revision, descriptor, changes, previous)
    return revision


def rpc(http, base, method, params=None):
    response = http.post(base+'/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params or {}})
    if response.status_code != 200:
        raise RuntimeError('Live MCP request failed.')
    body = response.json()
    if not isinstance(body.get('result'), dict):
        raise RuntimeError('Invalid live MCP response.')
    return body['result']


def mcp_gate_off(state, descriptor):
    version = state['secret_versions']['pptx-api-token']
    if not re.fullmatch(r'[1-9][0-9]*', version):
        raise RuntimeError('A pinned numeric API secret version is required.')
    token = private_value('secrets', 'versions', 'access', version, '--secret=pptx-api-token')
    with httpx.Client(timeout=30, trust_env=False, follow_redirects=False,
                      headers={'Authorization': 'Bearer '+token, 'Accept': 'application/json, text/event-stream'}) as http:
        source = http.get(state['api_url']+'/source')
        if source.status_code != 200 or source.json() != {'license': 'AGPL-3.0-only', 'revision': descriptor['revision'], 'source': SOURCE+'/tree/'+descriptor['revision']}:
            raise RuntimeError('Live source attribution mismatch.')
        tools = rpc(http, state['api_url'], 'tools/list')['tools']
        schema = next(t for t in tools if t['name'] == 'convert_pdf')['inputSchema']
        prop = schema['properties'].get('font_policy', {})
        if prop.get('enum') != ['preserve', 'poppins'] or prop.get('default') != 'poppins':
            raise RuntimeError('Live MCP policy schema mismatch.')
        result = rpc(http, state['api_url'], 'tools/call', {'name': 'convert_pdf', 'arguments':
            {'url': 'https://127.0.0.1/policy-gate-probe.pdf', 'wait_seconds': 0}})
        if result.get('isError') is not True or 'Poppins conversions are temporarily unavailable.' not in str(result.get('content', [])) or result.get('structuredContent', {}).get('job_id'):
            raise RuntimeError('Poppins gate-off refusal was not verified.')


def save(name, payload):
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', dir=EVIDENCE, delete=False, encoding='utf-8') as handle:
        temporary = Path(handle.name)
        json.dump(payload, handle, indent=2)
    os.replace(temporary, EVIDENCE/name)


def deploy():
    forward_guard()
    stage, changed, paused_here = 'preflight', False, False
    try:
        state = json.loads((EVIDENCE/'cloud-resources.json').read_text())
        descriptor = json.loads((EVIDENCE/'image.json').read_text())
        verify_release(descriptor)
        original_api, original_worker = describe(API), describe(WORKER)
        route(original_api); route(original_worker)
        base, worker_url = original_api['status']['url'], original_worker['status']['url']
        poppins_mode = value(original_api, 'ENABLE_POPPINS_JOBS')
        if (value(original_worker, 'COORDINATOR_URL') != base or value(original_api, 'WORKER_URL') != worker_url
                or poppins_mode not in (None, 'false', 'true')):
            raise RuntimeError('Only the known gate-off or steady-state, stable-URL forward upgrade is supported.')
        already_enabled = poppins_mode == 'true'
        assert_idle(); empty_queue()
        prior_queue = queue_state()
        stage = 'pause queue'
        if prior_queue == 'RUNNING':
            paused_here = True
            cloud('tasks', 'queues', 'pause', 'convert', '--location='+REGION)
        if queue_state() != 'PAUSED':
            raise RuntimeError('Queue pause was not observed.')
        empty_queue(); assert_idle()
        stage, changed = 'worker rollout', True
        worker_changes = {'COORDINATOR_URL': base, 'SOURCE_REVISION': descriptor['revision']}
        worker_revision = rollout(WORKER, descriptor, worker_changes, original_worker)
        stage = 'enabled API rollout' if already_enabled else 'gate-off API rollout'
        api_changes = {'ENABLE_POPPINS_JOBS': 'true' if already_enabled else 'false',
                       'SOURCE_REVISION': descriptor['revision'],
                       'SOURCE_URL': SOURCE+'/tree/'+descriptor['revision'], 'WORKER_URL': worker_url,
                       'PUBLIC_URL': base, 'SERVICE_URL': base}
        api_revision = rollout(API, descriptor, api_changes, original_api)
        stage = 'live verification' if already_enabled else 'live gate-off verification'
        verify_revision(WORKER, worker_revision, descriptor, worker_changes, original_worker)
        verify_revision(API, api_revision, descriptor, api_changes, original_api)
        state.update(api_url=base, worker_url=worker_url, source_revision=descriptor['revision'], image=descriptor['image'])
        if already_enabled:
            stage = 'restore queue'
            if paused_here:
                cloud('tasks', 'queues', 'resume', 'convert', '--location='+REGION)
            if queue_state() != prior_queue:
                raise RuntimeError('Queue state restoration was not observed.')
            stage = 'live verification'
            proof = default_poppins_smoke(state)
            marker_payload = {'stage': 'enabled', 'descriptor': descriptor, 'api_revision': api_revision,
                              'worker_revision': worker_revision, 'api_url': base, 'worker_url': worker_url,
                              'staged_at': time.time(), 'default_poppins_smoke': proof}
        else:
            mcp_gate_off(state, descriptor)
            marker_payload = {'stage': 'gated', 'descriptor': descriptor, 'api_revision': api_revision,
                              'worker_revision': worker_revision, 'api_url': base, 'worker_url': worker_url,
                              'staged_at': time.time()}
        empty_queue(); assert_idle()
        save('cloud-resources.json', state)
        save('forward-upgrade.json', marker_payload)
        if not already_enabled:
            stage = 'restore queue'
            if paused_here:
                cloud('tasks', 'queues', 'resume', 'convert', '--location='+REGION)
            if queue_state() != prior_queue:
                raise RuntimeError('Queue state restoration was not observed.')
        if already_enabled:
            print('Steady-state forward upgrade verified with Poppins enabled.')
        else:
            print('Gate-off forward upgrade verified. Run check_live.py mcp (explicit preserve), then enable-poppins.')
    except Exception:
        if paused_here and not changed:
            try:
                cloud('tasks', 'queues', 'resume', 'convert', '--location='+REGION)
            except Exception:
                raise RuntimeError('Forward upgrade stopped before rollout; queue restoration failed. Inspect queue state; no services were deliberately changed.') from None
        recovery = 'Services may have changed; inspect live revisions. No automatic rollback or Poppins enable was attempted.' if changed else 'No service rollout was attempted.'
        raise RuntimeError('Forward upgrade stopped at '+stage+'. '+recovery+' Private details withheld.') from None


def preserve_proof(marker, state):
    proof = json.loads((EVIDENCE/'live-mcp-proof.json').read_text())
    if proof.get('status') != 'pass' or proof.get('source_revision') != marker['descriptor']['revision'] or proof.get('endpoint') != state['api_url']+'/mcp':
        raise RuntimeError('A matching successful preserve live check is required.')
    jid = proof.get('converted_job', '')
    if not re.fullmatch(r'[0-9a-f]{12}', jid):
        raise RuntimeError('Invalid live check job reference.')
    job = firestore_db().document('jobs/'+jid).get(timeout=30).to_dict()
    if (not job or job.get('state') != 'done' or job.get('font_policy', 'preserve') != 'preserve'
            or job.get('created_at', 0) < marker['staged_at']):
        raise RuntimeError('The preserve smoke must be fresh and complete on this staged release.')


def default_poppins_smoke(state):
    token = private_value('secrets', 'versions', 'access', state['secret_versions']['pptx-api-token'], '--secret=pptx-api-token')
    with httpx.Client(timeout=30, trust_env=False, follow_redirects=False,
                      headers={'Authorization': 'Bearer '+token, 'Accept': 'application/json, text/event-stream'}) as http:
        result = rpc(http, state['api_url'], 'tools/call', {'name': 'convert_pdf', 'arguments':
            {'url': 'https://www.w3.org/WAI/ER/tests/xhtml/testfiles/resources/pdf/dummy.pdf', 'wait_seconds': 0}})
        for _ in range(120):
            if result.get('isError'):
                raise RuntimeError('Default Poppins live conversion failed.')
            job = result.get('structuredContent', {})
            if job.get('state') == 'done':
                if job.get('report', {}).get('font_policy') != 'poppins':
                    raise RuntimeError('Default live conversion did not report Poppins.')
                return {'job_id': job['job_id'], 'font_policy': 'poppins', 'status': 'pass'}
            if job.get('state') == 'failed' or not re.fullmatch(r'[0-9a-f]{12}', job.get('job_id', '')):
                raise RuntimeError('Default Poppins live conversion did not complete.')
            time.sleep(2)
            result = rpc(http, state['api_url'], 'tools/call', {'name': 'job_status', 'arguments': {'job_id': job['job_id']}})
    raise RuntimeError('Default Poppins live conversion timed out.')


def enable_poppins():
    forward_guard()
    stage = 'enable preflight'
    try:
        marker = json.loads((EVIDENCE/'forward-upgrade.json').read_text())
        state = json.loads((EVIDENCE/'cloud-resources.json').read_text())
        descriptor = json.loads((EVIDENCE/'image.json').read_text())
        if marker.get('stage') != 'gated' or marker.get('descriptor') != descriptor or state.get('source_revision') != descriptor['revision'] or state.get('image') != descriptor['image']:
            raise RuntimeError('A matching verified gate-off stage is required.')
        verify_release(descriptor)
        api, worker = describe(API), describe(WORKER)
        route(api, marker['api_url'], marker['api_revision']); route(worker, marker['worker_url'], marker['worker_revision'])
        for name, resource, revision in ((API, api, marker['api_revision']), (WORKER, worker, marker['worker_revision'])):
            verify_revision(name, revision, descriptor, {}, resource)
        if value(api, 'ENABLE_POPPINS_JOBS') != 'false' or value(api, 'WORKER_URL') != marker['worker_url'] or value(worker, 'COORDINATOR_URL') != marker['api_url'] or queue_state() != 'RUNNING':
            raise RuntimeError('Live stage or queue is not ready for release.')
        mcp_gate_off(state, descriptor)
        preserve_proof(marker, state)
        assert_idle(); empty_queue()
        # From this point a traffic update can expose Poppins. Never roll back
        # automatically, including when the update or following checks time out.
        marker.update(stage='enable-in-progress')
        save('forward-upgrade.json', marker)
        stage = 'gate-on API rollout'
        api_revision = rollout(API, descriptor, {'ENABLE_POPPINS_JOBS': 'true'}, api)
        route(describe(WORKER), marker['worker_url'], marker['worker_revision'])
        stage = 'default Poppins smoke'
        proof = default_poppins_smoke(state)
        marker.update(stage='enabled', api_revision=api_revision, default_poppins_smoke=proof)
        save('forward-upgrade.json', marker)
        print('Poppins public default enabled and live default conversion verified. Pre-protocol rollback is forbidden while Poppins work may exist.')
    except Exception:
        raise RuntimeError('Poppins release stopped at '+stage+'. Gate may be enabled if rollout started; inspect revisions. Do not downgrade or retry blindly; retain compatible services. Private details withheld.') from None


def enable_drive():
    state = json.loads((EVIDENCE/'cloud-resources.json').read_text())
    drive_reader = state.get('drive_reader') or ('pptx-drive-reader@'+PROJECT+'.iam.gserviceaccount.com')
    cloud('run', 'services', 'update', API, '--region='+REGION,
          '--update-env-vars=ENABLE_DRIVE_READER=true,DRIVE_READER_SERVICE_ACCOUNT='+drive_reader)
    revision = describe(API)['status'].get('latestCreatedRevisionName')
    if not revision:
        raise RuntimeError('Could not determine newly created API revision.')
    cloud('run', 'services', 'update-traffic', API, '--region='+REGION, '--to-revisions='+revision+'=100')
    print('Enabled Shared Drive reader on API revision '+revision+' using '+drive_reader+'. Grant this account Viewer access on the Shared Drive.')


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('action',choices=['prepare','build','deploy','enable-poppins','enable-drive'])
    EVIDENCE.mkdir(parents=True,exist_ok=True)
    try:
        {'prepare':prepare,'build':build,'deploy':deploy,'enable-poppins':enable_poppins,'enable-drive':enable_drive}[parser.parse_args().action]()
    except Exception as error:
        # Provider and transport exceptions can embed credentials or private URLs.
        if isinstance(error, RuntimeError) and str(error).startswith(('deployment safety gate:', 'Forward upgrade stopped', 'Poppins release stopped')):
            print(str(error), file=sys.stderr)
        else:
            print('Deployment action failed; private details withheld. Inspect the recorded stage and live state before retrying.', file=sys.stderr)
        raise SystemExit(1)
