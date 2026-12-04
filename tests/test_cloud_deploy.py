"""Deployment crash/retry and source-attribution regressions; no cloud calls."""
import importlib.util
import copy
import os
import contextlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('gcp_deploy',ROOT/'deploy/gcp.py')
gcp=importlib.util.module_from_spec(spec);spec.loader.exec_module(gcp)


class Deployment(unittest.TestCase):
    @unittest.skipUnless(shutil.which("git"), "Source archive check requires Git on host/CI")
    def test_dirty_build_refused_and_clean_build_pins_archive_digest(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);(root/'app').mkdir();source=root/'app/main.py';source.write_text('committed source')
            def git(*args):return subprocess.check_output(['git',*args],cwd=root,text=True)
            git('init','-b','feature');git('add','app/main.py')
            git('-c','user.name=Test','-c','user.email=test@example.invalid','commit','-m','fixture')
            evidence=root/'.quality';evidence.mkdir()
            (root/'.gitignore').write_text('.quality/\n');git('add','.gitignore');git('-c','user.name=Test','-c','user.email=test@example.invalid','commit','-m','ignore evidence')
            source.write_text('uncommitted source')
            with patch.object(gcp,'ROOT',root),patch.object(gcp,'EVIDENCE',evidence),patch.object(gcp,'cloud') as cloud:
                with self.assertRaisesRegex(RuntimeError,'Dirty builds'):gcp.build()
                cloud.assert_not_called()
                git('restore','app/main.py')
                def build(*args,**kwargs):
                    self.assertEqual(Path(args[2],'app/main.py').read_text(),'committed source')
                    return {'results':{'images':[{'digest':'sha256:'+'a'*64}]}}
                cloud.side_effect=build;gcp.build()
                value=json.loads((evidence/'image.json').read_text())
                self.assertTrue(value['image'].endswith('@sha256:'+'a'*64));self.assertEqual(value['revision'],git('rev-parse','HEAD').strip())
    def test_versionless_existing_secret_is_repaired_without_rotation(self):
        versions=[];writes=[]
        def cloud(*args,data=None):
            if args[:3]==('secrets','versions','list'):return versions
            if args[:3]==('secrets','versions','add'):
                self.assertEqual(len(data),64);writes.append(True);versions.append({'state':'ENABLED','name':'projects/p/secrets/fixture/versions/1'})
            return {}
        with patch.object(gcp,'cloud',side_effect=cloud):
            gcp.ensure_secret('fixture','api@example.invalid');gcp.ensure_secret('fixture','api@example.invalid')
        self.assertEqual(len(writes),1)
    def test_deploy_fails_closed_before_any_cloud_mutation(self):
        # Until admission and deploy are fenced by a shared, durable lease,
        # the legacy deploy sequence cannot safely drain or upgrade live jobs.
        with patch.dict(os.environ, {'FORWARD_ONLY_POLICY_UPGRADE':'0'}),patch.object(gcp,'cloud') as cloud:
            for action in (gcp.deploy,gcp.enable_poppins):
                with self.assertRaisesRegex(RuntimeError, 'deployment safety gate'):
                    action()
            cloud.assert_not_called()
    def test_enabled_numeric_version_is_pinned_instead_of_disabled_latest(self):
        def cloud(*args,**kwargs):
            if args[:3]==('secrets','versions','list'):
                return [{'name':'projects/p/secrets/fixture/versions/5','state':'ENABLED'}]
            if args[:3]==('secrets','versions','add'):raise AssertionError('Unexpected secret rotation')
            return {}
        with patch.object(gcp,'cloud',side_effect=cloud):
            self.assertEqual(gcp.ensure_secret('fixture','api@example.invalid'),'5')

    def test_denied_lookup_does_not_attempt_create(self):
        with patch.object(gcp,'cloud',side_effect=RuntimeError('PERMISSION_DENIED: resource may not exist')) as cloud:
            with self.assertRaises(RuntimeError):gcp.ensure(['describe'],['create'])
            self.assertEqual(cloud.call_count,1)


DESCRIPTOR={'image':'registry/service@sha256:'+'a'*64,'revision':'b'*40}


class FakeCloud:
    def __init__(self, queue='RUNNING', fail_at=None):
        self.queue=queue;self.calls=[];self.fail_at=fail_at;self.services={};self.revisions={}
        self.tasks=[]
        for name,url in ((gcp.API,'https://api-test.a.run.app'),(gcp.WORKER,'https://worker-test.a.run.app')):
            env={'SOURCE_REVISION':'c'*40}
            env.update({'WORKER_URL':'https://worker-test.a.run.app', 'API_TOKEN':None} if name==gcp.API else {'COORDINATOR_URL':'https://api-test.a.run.app'})
            entries=[{'name':k,'value':v} if v is not None else {'name':k,'valueFrom':{'secretKeyRef':{'name':'api-secret','key':'1'}}} for k,v in env.items()]
            self.services[name]={'metadata':{'generation':1},'spec':{'traffic':[{'revisionName':name+'-r0','percent':100}],
                'template':{'spec':{'serviceAccountName':name+'@example.invalid','containers':[{'image':'old','env':entries}]}}},
                'status':{'url':url,'traffic':[{'revisionName':name+'-r0','percent':100}], 'latestCreatedRevisionName':name+'-r0',
                          'latestReadyRevisionName':name+'-r0','observedGeneration':1,'conditions':[{'type':'Ready','status':'True'}]}}
            self.revisions[name+'-r0']={'spec':copy.deepcopy(self.services[name]['spec']['template']['spec']),
                'status':{'imageDigest':'old','conditions':[{'type':'Ready','status':'True'}]}}
    def __call__(self,*args,**kwargs):
        self.calls.append(args)
        if self.fail_at==len(self.calls): raise RuntimeError('denied private-url?secret=do-not-echo')
        if args[:3]==('run','services','describe'):return copy.deepcopy(self.services[args[3]])
        if args[:3]==('run','revisions','describe'):return copy.deepcopy(self.revisions[args[3]])
        if args[:2]==('run','deploy'):
            name=args[2];s=self.services[name];generation=s['metadata']['generation']+1
            updates=next(v.split('=',1)[1] for v in args if v.startswith('--update-env-vars=')).split(',')
            env=gcp.environment(s)
            for item in updates:
                key,value=item.split('=',1);env[key]={'name':key,'value':value}
            s['spec']['template']['spec']['containers'][0]['env']=list(env.values())
            revision=name+'-r'+str(generation)
            s['metadata']['generation']=generation;s['status']['observedGeneration']=generation
            # Like live Cloud Run, a no-traffic revision is created Ready but the
            # service keeps reporting the routed revision as latestReady.
            s['status']['latestCreatedRevisionName']=revision
            self.revisions[revision]={'spec':copy.deepcopy(s['spec']['template']['spec']),
                'status':{'imageDigest':DESCRIPTOR['image'],'conditions':[{'type':'Ready','status':'True'}]}}
            return {}
        if args[:3]==('run','services','update-traffic'):
            name=args[3];revision=next(v.split('=',1)[1].rsplit('=',1)[0] for v in args if v.startswith('--to-revisions='))
            self.services[name]['status']['traffic']=[{'revisionName':revision,'percent':100}]
            self.services[name]['spec']['traffic']=[{'revisionName':revision,'percent':100}]
            self.services[name]['status']['latestReadyRevisionName']=revision
            return {}
        if args[:3]==('tasks','queues','describe'):return {'state':self.queue}
        if args[:3]==('tasks','queues','pause'):self.queue='PAUSED';return {}
        if args[:3]==('tasks','queues','resume'):self.queue='RUNNING';return {}
        if args[:2]==('tasks','list'):return self.tasks
        raise AssertionError(args)


class ForwardRelease(unittest.TestCase):
    @contextlib.contextmanager
    def setup(self, cloud=None, idle=None, gate=None):
        cloud=cloud or FakeCloud()
        with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
            evidence=Path(directory)
            (evidence/'cloud-resources.json').write_text(json.dumps({'secret_versions':{'pptx-api-token':'1'}}))
            (evidence/'image.json').write_text(json.dumps(DESCRIPTOR))
            stack.enter_context(patch.object(gcp,'EVIDENCE',evidence))
            stack.enter_context(patch.dict(os.environ,{'FORWARD_ONLY_POLICY_UPGRADE':'1'}))
            stack.enter_context(patch.object(gcp,'cloud',side_effect=cloud))
            stack.enter_context(patch.object(gcp,'verify_release'))
            idle_mock=stack.enter_context(patch.object(gcp,'assert_idle',side_effect=idle))
            gate_mock=stack.enter_context(patch.object(gcp,'mcp_gate_off',side_effect=gate))
            yield cloud,evidence,idle_mock,gate_mock

    def test_success_worker_first_explicit_false_exact_routes_and_no_secrets_reset(self):
        with self.setup() as (cloud,evidence,idle,gate):
            gcp.deploy()
            deploys=[c for c in cloud.calls if c[:2]==('run','deploy')]
            self.assertEqual([c[2] for c in deploys],[gcp.WORKER,gcp.API])
            self.assertTrue(all('--no-traffic' in c and '--image='+DESCRIPTOR['image'] in c for c in deploys))
            self.assertIn('ENABLE_POPPINS_JOBS=false',str(deploys[1]))
            self.assertNotIn('--set-secrets',str(cloud.calls));self.assertNotIn('ENABLE_POPPINS_JOBS=true',str(cloud.calls))
            self.assertEqual(cloud.queue,'RUNNING');self.assertEqual(idle.call_count,3);gate.assert_called_once()
            self.assertEqual(json.loads((evidence/'forward-upgrade.json').read_text())['stage'],'gated')
            secret=gcp.environment(cloud.services[gcp.API])['API_TOKEN']
            self.assertIn('valueFrom',secret)

    def test_prior_paused_queue_remains_paused(self):
        with self.setup(FakeCloud(queue='PAUSED')) as (cloud,_,_,_):
            gcp.deploy();self.assertEqual(cloud.queue,'PAUSED')
            self.assertFalse(any(c[:3]==('tasks','queues','resume') for c in cloud.calls))

    def test_nonempty_or_unknown_queue_refused(self):
        for tasks in ([{'name':'pending'}],None):
            cloud=FakeCloud();cloud.tasks=tasks
            with self.setup(cloud):
                with self.assertRaises(RuntimeError):gcp.deploy()
                self.assertFalse(any(c[:2]==('run','deploy') for c in cloud.calls))

    def test_active_work_after_pause_restores_only_queue(self):
        with self.setup(idle=[None,RuntimeError('active')]) as (cloud,_,_,_):
            with self.assertRaises(RuntimeError):gcp.deploy()
            self.assertEqual(cloud.queue,'RUNNING')
            self.assertFalse(any(c[:2]==('run','deploy') for c in cloud.calls))

    def test_every_provider_failure_stops_rollout_without_enable_or_downgrade(self):
        with self.setup() as (successful,_,_,_):gcp.deploy()
        for failure in range(1,len(successful.calls)+1):
            cloud=FakeCloud(fail_at=failure)
            with self.subTest(failure=failure),self.setup(cloud):
                with self.assertRaises(RuntimeError) as caught:gcp.deploy()
                self.assertNotIn('do-not-echo',str(caught.exception))
                self.assertNotIn('ENABLE_POPPINS_JOBS=true',str(cloud.calls))
                # Only restoring a pause is permitted after a pre-rollout failure.
                later=cloud.calls[failure:]
                self.assertTrue(all(c[:3]==('tasks','queues','resume') for c in later))
                if any(c[:2]==('run','deploy') for c in cloud.calls):
                    self.assertFalse(any(c[:3]==('tasks','queues','resume') for c in later))

    def test_gate_probe_failure_keeps_queue_paused_and_never_enables(self):
        with self.setup(gate=RuntimeError('bad schema')) as (cloud,_,_,_):
            with self.assertRaises(RuntimeError):gcp.deploy()
            self.assertEqual(cloud.queue,'PAUSED')
            self.assertNotIn('ENABLE_POPPINS_JOBS=true',str(cloud.calls))

    def test_preflight_tags_mixed_traffic_and_legacy_target_mismatch_refused(self):
        for change in ('tag','split','url'):
            cloud=FakeCloud()
            if change=='tag':cloud.services[gcp.API]['spec']['traffic'][0]['tag']='old'
            elif change=='split':cloud.services[gcp.API]['status']['traffic'][0]['percent']=99
            else:cloud.services[gcp.WORKER]['spec']['template']['spec']['containers'][0]['env'].append({'name':'COORDINATOR_URL','value':'https://other.a.run.app'})
            with self.subTest(change=change),self.setup(cloud):
                with self.assertRaises(RuntimeError):gcp.deploy()
                self.assertFalse(any(c[:2]==('run','deploy') for c in cloud.calls))

    def test_wrong_staged_digest_blocks_routing(self):
        cloud=FakeCloud()
        original=cloud.__call__
        def call(*args,**kwargs):
            result=original(*args,**kwargs)
            if args[:3]==('run','revisions','describe'):result['status']['imageDigest']='wrong'
            return result
        with self.setup(cloud):
            with patch.object(gcp,'cloud',side_effect=call):
                with self.assertRaises(RuntimeError):gcp.deploy()
            self.assertFalse(any(c[:3]==('run','services','update-traffic') for c in cloud.calls))

    def test_enable_requires_fresh_proof_and_never_downgrades_after_failure(self):
        with self.setup() as (cloud,evidence,_,_):
            gcp.deploy();start=len(cloud.calls)
            with patch.object(gcp,'preserve_proof',side_effect=RuntimeError('missing')):
                with self.assertRaises(RuntimeError):gcp.enable_poppins()
            self.assertFalse(any(c[:2]==('run','deploy') for c in cloud.calls[start:]))
            with patch.object(gcp,'preserve_proof'),patch.object(gcp,'default_poppins_smoke',side_effect=RuntimeError('smoke')):
                with self.assertRaises(RuntimeError):gcp.enable_poppins()
            marker=json.loads((evidence/'forward-upgrade.json').read_text())
            self.assertEqual(marker['stage'],'enable-in-progress')
            self.assertEqual(gcp.value(cloud.services[gcp.API],'ENABLE_POPPINS_JOBS'),'true')
            calls=len(cloud.calls)
            with self.assertRaises(RuntimeError):gcp.enable_poppins()
            self.assertEqual(len(cloud.calls),calls)

    def test_enable_success_requires_compatible_worker_and_default_smoke(self):
        with self.setup() as (cloud,evidence,_,_):
            gcp.deploy()
            with patch.object(gcp,'preserve_proof'),patch.object(gcp,'default_poppins_smoke',return_value={'status':'pass','font_policy':'poppins'}) as smoke:
                gcp.enable_poppins();smoke.assert_called_once()
            self.assertEqual(json.loads((evidence/'forward-upgrade.json').read_text())['stage'],'enabled')

    def test_idle_checks_fail_closed_on_incomplete_or_active_metadata(self):
        counters={'active':0,'running':0,'reserved':0}
        gcp.check_idle_records(counters,[],[])
        for c,jobs,attempts in ((None,[],[]),({'active':False,'running':0,'reserved':0},[],[]),
             (counters,[{'state':'queued','cleanup_pending':False}],[]),
             (counters,[{'state':'done','cleanup_pending':True}],[]),
             (counters,[],[{'phase':'active'}])):
            with self.assertRaises(RuntimeError):gcp.check_idle_records(c,jobs,attempts)

    def test_live_gate_probe_rejects_old_schema_or_wrong_default(self):
        from unittest.mock import MagicMock
        state={'secret_versions':{'pptx-api-token':'1'},'api_url':'https://api-test.a.run.app'}
        for default in (None,'preserve','poppins'):
            schema={'properties':{}}
            if default:schema['properties']['font_policy']={'enum':['preserve','poppins'],'default':default}
            response=MagicMock(status_code=200)
            response.json.return_value={'license':'AGPL-3.0-only','revision':DESCRIPTOR['revision'],'source':gcp.SOURCE+'/tree/'+DESCRIPTOR['revision']}
            with patch.object(gcp,'private_value',return_value='private-token'),patch.object(gcp.httpx,'Client') as client,patch.object(gcp,'rpc') as rpc:
                client.return_value.__enter__.return_value.get.return_value=response
                rpc.side_effect=[{'tools':[{'name':'convert_pdf','inputSchema':schema}]},{'isError':True,'content':[{'text':'Poppins conversions are temporarily unavailable.'}]}]
                if default=='poppins':gcp.mcp_gate_off(state,DESCRIPTOR)
                else:
                    with self.assertRaises(RuntimeError):gcp.mcp_gate_off(state,DESCRIPTOR)
                    self.assertEqual(rpc.call_count,1)

    def test_steady_state_deploy_preserves_enabled_poppins(self):
        cloud=FakeCloud()
        cloud.services[gcp.API]['spec']['template']['spec']['containers'][0]['env'].append({'name':'ENABLE_POPPINS_JOBS','value':'true'})
        events=[]
        original_call=cloud.__call__
        def tracked(*args,**kwargs):
            if args[:3]==('tasks','queues','resume'):events.append('resume')
            return original_call(*args,**kwargs)
        with self.setup(cloud) as (c,evidence,idle,gate),patch.object(gcp,'cloud',side_effect=tracked),patch.object(gcp,'default_poppins_smoke',side_effect=lambda s:(events.append('smoke') or {'status':'pass','font_policy':'poppins'})) as smoke:
            gcp.deploy()
            deploys=[call for call in c.calls if call[:2]==('run','deploy')]
            self.assertEqual([call[2] for call in deploys],[gcp.WORKER,gcp.API])
            self.assertIn('ENABLE_POPPINS_JOBS=true',str(deploys[1]))
            gate.assert_not_called()
            smoke.assert_called_once()
            self.assertEqual(events,['resume','smoke'])
            self.assertEqual(c.queue,'RUNNING')
            self.assertEqual(json.loads((evidence/'forward-upgrade.json').read_text())['stage'],'enabled')

    def test_enable_drive_routes_traffic_to_new_revision(self):
        calls=[]
        def fake_cloud(*args,**kwargs):
            calls.append(args)
            if args[:3]==('run','services','describe'):
                return {'status':{'latestCreatedRevisionName':'pdf-to-pptx-api-00009-abc'}}
            return {}
        with tempfile.TemporaryDirectory() as directory,patch.object(gcp,'EVIDENCE',Path(directory)),patch.object(gcp,'cloud',side_effect=fake_cloud):
            (Path(directory)/'cloud-resources.json').write_text(json.dumps({'drive_reader':'dr@example.invalid'}))
            gcp.enable_drive()
        self.assertTrue(any(c[:3]==('run','services','update') and 'ENABLE_DRIVE_READER=true' in str(c) for c in calls))
        self.assertIn(('run','services','update-traffic',gcp.API,'--region='+gcp.REGION,'--to-revisions=pdf-to-pptx-api-00009-abc=100'),calls)


if __name__=='__main__':unittest.main()
