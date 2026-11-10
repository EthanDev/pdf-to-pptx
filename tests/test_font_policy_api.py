"""Per-job policy contract and forwarding, without external services."""
import asyncio
import os
from pathlib import Path
import sys
from unittest.mock import patch, MagicMock

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
os.environ.setdefault('API_TOKEN', 't' * 32)
import jobs
import main
import cloud_worker
from cloud_state import CloudJobs, jobkey, Rejected, Busy, Full, COUNTERS
from test_cloud_state import Repo, Objects, Queue
import settings


def test_schema_and_rest():
    client = TestClient(main.app)  # REST does not need the one-shot MCP lifespan.
    headers = {'Authorization': 'Bearer ' + main.TOKEN}
    tool = next(t for t in asyncio.run(main.mcp.list_tools()) if t.name == 'convert_pdf')
    prop = tool.inputSchema['properties']['font_policy']
    assert prop['enum'] == ['preserve', 'poppins'] and prop['default'] == 'poppins'
    with patch.object(jobs, 'start', return_value='a' * 12) as start:
        assert client.post('/convert', headers=headers, json={'url': 'https://x', 'font_policy': 'bad'}).status_code == 422
        assert client.post('/convert', headers=headers, json={'url': 'https://x'}).status_code == 202
        assert start.call_args.kwargs['font_policy'] == 'poppins'
        assert client.post('/convert', headers=headers, json={'url': 'https://x', 'font_policy': 'preserve'}).status_code == 202
        assert start.call_args.kwargs['font_policy'] == 'preserve'
        assert client.post('/convert', headers=headers, json={'url': 'https://x', 'font_policy': 'poppins'}).status_code == 202
        assert start.call_args.kwargs['font_policy'] == 'poppins'
    client.close()


def test_mcp_forwarding():
    with patch.object(jobs, 'start', return_value='a' * 12) as start, patch.object(jobs, 'get', return_value={'job_id': 'a'*12, 'state': 'queued', 'created': 'now'}):
        asyncio.run(main.convert_pdf('https://x', 0, 'poppins'))
        assert start.call_args.kwargs['font_policy'] == 'poppins'


PROTOCOL = 'font-policy-v1'
NONCE = 'b' * 32


def test_cloud_policy_and_retry():
    repo = Repo()
    cloud = CloudJobs(repo, Objects(), Queue(), b'k'*32, settings.LIMITS, now=lambda: 1000, allow_poppins=True)
    def claim(jid):
        return cloud.claim(jid, cloud.capability(jid), font_policy_protocol=PROTOCOL, font_policy_nonce=NONCE)
    for invalid in ('wrong', None, [], True):
        with pytest.raises(ValueError): cloud.start('https://x', font_policy=invalid)
    jid = cloud.start('https://x', font_policy='poppins')
    assert repo.get(jobkey(jid))['font_policy'] == 'poppins'
    first = claim(jid)
    assert first['font_policy'] == 'poppins' and first['font_policy_protocol'] == PROTOCOL
    cloud.fail(jid, first['attempt_id'], first['credential'], 'retry', retry=True)
    retry = claim(jid)
    assert retry['font_policy'] == 'poppins'
    cloud.fail(jid, retry['attempt_id'], retry['credential'], 'stop')
    legacy = cloud.start('https://x')
    del repo.data[jobkey(legacy)]['font_policy']
    assert claim(legacy)['font_policy'] == 'preserve'
    bad = cloud.start('https://x')
    repo.data[jobkey(bad)]['font_policy'] = 'wrong'
    with pytest.raises((ValueError, Rejected)): cloud.claim(bad, cloud.capability(bad))
    assert repo.get(jobkey(bad))['state'] == 'queued'


def test_poppins_completion_requires_negotiated_attempt_and_report():
    repo, objects = Repo(), Objects()
    cloud = CloudJobs(repo, objects, Queue(), b'k'*32, settings.LIMITS, now=lambda: 1000, allow_poppins=True)
    jid = cloud.start('https://x', font_policy='poppins')
    claim = cloud.claim(jid, cloud.capability(jid), font_policy_protocol=PROTOCOL, font_policy_nonce=NONCE)
    aid, token = claim['attempt_id'], claim['credential']
    uri = cloud.upload(jid, aid, token, 3)
    objects.upload(uri, b'PKx')
    from cloud_state import attemptkey
    ak = attemptkey(jid, aid)
    attempt_before, job_before = repo.get(ak), repo.get(jobkey(jid))
    for report in ({'pages': 1}, {'pages': 1, 'font_policy': 'preserve'}, {'pages': 1, 'font_policy': None}):
        with pytest.raises(Rejected): cloud.finish(jid, aid, token, report, 'a.pptx')
        assert repo.get(ak) == attempt_before and repo.get(jobkey(jid)) == job_before
        assert attempt_before['final'] not in objects.data
    repo.data[ak]['font_policy_protocol'] = None
    with pytest.raises(Rejected): cloud.finish(jid, aid, token, {'pages': 1, 'font_policy': 'poppins'}, 'a.pptx')
    assert repo.get(jobkey(jid))['state'] == 'running'
    repo.data[ak]['font_policy_protocol'] = PROTOCOL
    repo.data[ak]['font_policy'] = 'preserve'
    with pytest.raises(Rejected): cloud.finish(jid, aid, token, {'pages': 1, 'font_policy': 'poppins'}, 'a.pptx')
    repo.data[ak]['font_policy'] = 'poppins'
    cloud.finish(jid, aid, token, {'pages': 1, 'font_policy': 'poppins'}, 'a.pptx')
    assert cloud.get(jid)['state'] == 'done'


def test_poppins_admission_gate():
    with patch.dict(os.environ, {'ENABLE_POPPINS_JOBS': 'false'}):
        cloud = CloudJobs(Repo(), Objects(), Queue(), b'k'*32, settings.LIMITS)
        with pytest.raises(Full): cloud.start('https://x', font_policy='poppins')
        assert cloud.start('https://x', font_policy='preserve')
    with patch.dict(os.environ, {'ENABLE_POPPINS_JOBS': 'true'}):
        cloud = CloudJobs(Repo(), Objects(), Queue(), b'k'*32, settings.LIMITS)
        assert cloud.start('https://x', font_policy='poppins')


def test_old_worker_cannot_claim_poppins_even_after_deadline_or_attempts():
    clock = [1000]
    repo = Repo()
    cloud = CloudJobs(repo, Objects(), Queue(), b'k'*32, settings.LIMITS, now=lambda: clock[0], allow_poppins=True)
    jid = cloud.start('https://x', font_policy='poppins')
    original, counters = repo.get(jobkey(jid)), repo.get(COUNTERS)
    for kwargs in ({}, {'font_policy_protocol': PROTOCOL}, {'font_policy_protocol': 'old', 'font_policy_nonce': NONCE},
                   {'font_policy_protocol': PROTOCOL, 'font_policy_nonce': 'x'*32},
                   {'font_policy_protocol': PROTOCOL, 'font_policy_nonce': []}):
        with pytest.raises(Busy): cloud.claim(jid, cloud.capability(jid), **kwargs)
        assert repo.get(jobkey(jid)) == original
        assert repo.get(COUNTERS) == counters
        assert not any(key.startswith('attempts/') for key in repo.data)
    clock[0] += 1801
    with pytest.raises(Busy): cloud.claim(jid, cloud.capability(jid))
    assert repo.get(jobkey(jid)) == original and repo.get(COUNTERS) == counters


def test_old_worker_can_claim_legacy_preserve():
    repo = Repo()
    cloud = CloudJobs(repo, Objects(), Queue(), b'k'*32, settings.LIMITS, now=lambda: 1000)
    jid = cloud.start('https://x')
    del repo.data[jobkey(jid)]['font_policy']
    result = cloud.claim(jid, cloud.capability(jid))
    assert result['terminal'] is False and result['font_policy'] == 'preserve'
    assert repo.get(jobkey(jid))['state'] == 'running'


@pytest.mark.parametrize('policy', ['preserve', 'poppins'])
def test_old_coordinator_worker_retry_exhaustion_without_fetch(policy, tmp_path):
    # Emulate a pre-protocol coordinator against the actual durable state machine:
    # it reads no policy during claim, ignores the new request fields, and omits
    # policy/ack in the response, but still executes real fail/retry cleanup.
    repo, objects = Repo(), Objects()
    cloud = CloudJobs(repo, objects, Queue(), b'k'*32, settings.LIMITS, now=lambda: 1000, allow_poppins=True)
    jid = cloud.start('https://private.example/x.pdf', font_policy=policy)
    capability = cloud.capability(jid)
    client = MagicMock()
    def post(url, **kwargs):
        response = MagicMock(status_code=200)
        if url.endswith('/claim'):
            record = repo.data[jobkey(jid)]
            selected = record.pop('font_policy', None)
            try:
                result = cloud.claim(jid, capability)
            finally:
                repo.data[jobkey(jid)]['font_policy'] = selected
            result.pop('font_policy', None)
            response.json.return_value = result
        elif url.endswith('/fail'):
            body = kwargs['json']
            assert body['retry'] is True
            cloud.fail(jid, body['attempt_id'], kwargs['headers']['Authorization'][7:], body['error'], retry=True)
            response.json.return_value = {}
        else:
            raise AssertionError('Old-coordinator rollback must not upload or finish')
        return response
    client.post.side_effect = post
    with patch.object(cloud_worker.os, 'setsid'), patch.object(cloud_worker.os, 'dup2'), patch.object(cloud_worker, 'parent_death'), patch.object(cloud_worker.signal, 'signal'), patch.object(cloud_worker.signal, 'alarm'), patch.object(cloud_worker.httpx, 'Client') as http, patch.object(cloud_worker.fetch, 'fetch_pdf') as fetch, patch.object(cloud_worker.multiprocessing, 'get_context') as context:
        http.return_value.__enter__.return_value = client
        for count in range(1, 4):
            with pytest.raises(RuntimeError): cloud_worker.attempt(jid, capability, 'https://coordinator', str(tmp_path), 1)
            record = repo.get(jobkey(jid))
            assert len(record['attempts']) == count and record['font_policy'] == policy
            assert record['state'] == ('failed' if count == 3 else 'queued')
            assert repo.get(COUNTERS)['running'] == repo.get(COUNTERS)['reserved'] == 0
        with pytest.raises(RuntimeError): cloud_worker.attempt(jid, capability, 'https://coordinator', str(tmp_path), 1)
        fetch.assert_not_called()
        context.assert_not_called()
        assert not objects.data
    assert sum(c.args[0].endswith('/fail') for c in client.post.call_args_list) == 3


def test_local_start_policy(tmp_path):
    with patch.object(jobs, 'DATA', tmp_path), patch.object(jobs.POOL, 'submit') as submit:
        for invalid in ('wrong', None, [], True):
            with pytest.raises(ValueError): jobs.start('https://x', font_policy=invalid)
        jid = jobs.start('https://x', font_policy='poppins')
        assert jobs.get(jid)['font_policy'] == 'poppins'
        assert submit.call_args.args[-1] == 'poppins'
        jid = jobs.start('https://x')
        assert jobs.get(jid)['font_policy'] == 'preserve'
        assert submit.call_args.args[-1] == 'preserve'


def test_local_worker_forwards(tmp_path):
    jid = 'a'*12
    (tmp_path / jid).mkdir()
    with patch.object(jobs, 'DATA', tmp_path), patch.object(jobs.fetch, 'fetch_pdf', return_value=(b'%PDF', 'file.pdf')), patch.object(jobs.multiprocessing, 'get_context') as context:
        jobs._write(jid, {'job_id': jid, 'state': 'queued'})
        process = context.return_value.Process.return_value
        process.exitcode = 1
        process.is_alive.return_value = False
        # A legacy local invocation and an explicit preserve must ignore any
        # converter environment default, as must cloud claims from older APIs.
        with patch.dict(os.environ, {'PDF_TO_PPTX_FONT_POLICY': 'poppins'}):
            jobs._run(jid, 'https://x', settings.LIMITS)
            assert context.return_value.Process.call_args.kwargs['args'][2] == 'preserve'
            jobs._run(jid, 'https://x', settings.LIMITS, 'preserve')
            assert context.return_value.Process.call_args.kwargs['args'][2] == 'preserve'
            jobs._run(jid, 'https://x', settings.LIMITS, 'poppins')
            assert context.return_value.Process.call_args.kwargs['args'][2] == 'poppins'
        context.reset_mock()
        jobs._run(jid, 'https://x', settings.LIMITS, 'invalid')
        context.return_value.Process.assert_not_called()
        assert jobs.get(jid)['state'] == 'failed'


def test_cloud_worker_claim_boundary(tmp_path):
    import cloud_state
    claim_token = 'c'*64
    jid = 'a'*12
    def run(policy, *, mode='good', terminal=False):
        claim = {'terminal': terminal, 'font_policy': policy}
        if not terminal:
            claim.update(attempt_id='a'*32, credential='d'*64, budget=5, limits=settings.LIMITS, url='https://x')
        client = MagicMock()
        def post(url, **kwargs):
            response = MagicMock(status_code=200)
            if url.endswith('/claim'):
                body = kwargs['json']
                assert body['font_policy_protocol'] == PROTOCOL
                nonce = body['font_policy_nonce']
                if mode not in ('old', 'legacy-with-policy'):
                    claim.update(font_policy_protocol=PROTOCOL, font_policy_nonce=nonce,
                                 font_policy_ack=cloud_state.font_policy_ack(claim_token, jid, claim.get('attempt_id', ''), terminal, policy, nonce))
                if mode == 'old': claim.pop('font_policy')
                if mode == 'wrong-key':
                    claim['font_policy_ack'] = cloud_state.font_policy_ack('e'*64, jid, claim.get('attempt_id', ''), terminal, policy, nonce)
                if mode == 'replay':
                    claim['font_policy_ack'] = cloud_state.font_policy_ack(claim_token, jid, claim.get('attempt_id', ''), terminal, policy, 'f'*32)
                if mode == 'invalid-policy': claim['font_policy'] = 'unknown'
                if mode == 'tamper': claim['font_policy'] = 'preserve' if policy == 'poppins' else 'poppins'
                if mode == 'nonce': claim['font_policy_nonce'] = '0'*32
                if mode == 'protocol': claim['font_policy_protocol'] = 'other'
                if mode == 'missing-policy': claim.pop('font_policy')
                if mode == 'missing-ack': claim.pop('font_policy_ack')
                response.json.return_value = claim
            else:
                response.json.return_value = {}
            return response
        client.post.side_effect = post
        process = MagicMock(exitcode=1)
        process.is_alive.return_value = False
        with patch.object(cloud_worker.os, 'setsid'), patch.object(cloud_worker.os, 'dup2'), patch.object(cloud_worker, 'parent_death'), patch.object(cloud_worker.signal, 'signal'), patch.object(cloud_worker.signal, 'alarm'), patch.object(cloud_worker.secrets, 'token_hex', return_value='b'*32), patch.object(cloud_worker.httpx, 'Client') as http, patch.object(cloud_worker.fetch, 'fetch_pdf', return_value=(b'%PDF', 'x.pdf')) as fetch, patch.object(cloud_worker.multiprocessing, 'get_context') as context:
            http.return_value.__enter__.return_value = client
            context.return_value.Process.return_value = process
            if mode == 'good':
                cloud_worker.attempt(jid, claim_token, 'https://coordinator', str(tmp_path), 1)
            else:
                with pytest.raises(RuntimeError): cloud_worker.attempt(jid, claim_token, 'https://coordinator', str(tmp_path), 1)
            return context, fetch, client
    for policy in ('poppins', 'preserve'):
        context, _, _ = run(policy)
        assert context.return_value.Process.call_args.kwargs['args'][2] == policy
    for mode in ('old', 'legacy-with-policy', 'invalid-policy', 'tamper', 'nonce', 'wrong-key', 'replay', 'protocol', 'missing-policy', 'missing-ack'):
        context, fetch, client = run('poppins', mode=mode)
        context.return_value.Process.assert_not_called()
        fetch.assert_not_called()
        fail = [c for c in client.post.call_args_list if c.args[0].endswith('/fail')]
        assert len(fail) == 1 and fail[0].kwargs['json']['retry'] is True
    context, fetch, _ = run('preserve', terminal=True)
    context.return_value.Process.assert_not_called()
    fetch.assert_not_called()
    context, fetch, client = run('preserve', mode='old', terminal=True)
    context.return_value.Process.assert_not_called()
    fetch.assert_not_called()
    assert not any(c.args[0].endswith('/fail') for c in client.post.call_args_list)
