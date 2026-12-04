"""Cloud API auth boundaries and unchanged MCP/REST behavior; no network."""
import asyncio
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'app'))
os.environ.update(API_TOKEN='t'*32,DATA_DIR=tempfile.mkdtemp(),PUBLIC_URL='http://x',
                  SERVICE_URL='https://api.example.run.app',MAINTENANCE_IDENTITY='scheduler@example.iam.gserviceaccount.com')
import jobs,main,cloud_routes
from cloud_state import TooMany,Full
from test_cloud_state import Repo,Objects,Queue
from cloud_state import CloudJobs
import settings
from fastapi.testclient import TestClient

# main already mounted MCP at '/', so place internal routes before that mount.
main.app.router.routes[-1:-1]=cloud_routes.router.routes
AUTH={'Authorization':'Bearer '+'t'*32}


class HTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.clock=1000
        cls.backend=CloudJobs(Repo(),Objects(),Queue(),b'k'*32,settings.LIMITS,now=lambda:cls.clock)
        cls.patches=[patch.object(jobs,'CLOUD',True),patch.object(jobs,'backend',cls.backend),
                     patch.object(jobs,'start',cls.backend.start),patch.object(jobs,'get',cls.backend.get),
                     patch.object(jobs,'read_file',cls.backend.read_file),patch.object(jobs,'recover',cls.backend.recover),
                     patch.object(jobs,'TooManyJobs',TooMany),patch.object(jobs,'ServiceFull',Full)]
        for p in cls.patches:p.start()
        cls.context=TestClient(main.app);cls.client=cls.context.__enter__()
    @classmethod
    def tearDownClass(cls):
        cls.context.__exit__(None,None,None)
        for p in reversed(cls.patches):p.stop()
    def test_internal_scope(self):
        jid=self.backend.start('https://source.example/a.pdf')
        self.assertEqual(self.client.post(f'/internal/jobs/{jid}/claim',headers=AUTH).status_code,403)
        cap=self.backend.capability(jid)
        claim=self.client.post(f'/internal/jobs/{jid}/claim',headers={'Authorization':'Bearer '+cap})
        self.assertEqual(claim.status_code,200)
        result=claim.json()
        wrong=self.client.post(f'/internal/jobs/{jid}/upload',headers={'Authorization':'Bearer '+cap},
                               json={'attempt_id':result['attempt_id'],'size':10})
        self.assertEqual(wrong.status_code,403)
    def test_poppins_gate_returns_explicit_service_error(self):
        with patch.dict(os.environ, {'ENABLE_POPPINS_JOBS':'false'}):
            backend=CloudJobs(Repo(),Objects(),Queue(),b'k'*32,settings.LIMITS,now=lambda:1000)
        with patch.object(jobs,'start',backend.start):
            for body in ({'url':'https://x'}, {'url':'https://x','font_policy':'poppins'}):
                response=self.client.post('/convert',headers=AUTH,json=body)
                self.assertEqual(response.status_code,503)
                self.assertIn('temporarily unavailable',response.json()['detail'])
            self.assertFalse(backend.repo.active())
            self.assertEqual(self.client.post('/convert',headers=AUTH,json={'url':'https://x','font_policy':'preserve'}).status_code,202)
    def test_gate_on_rest_default_is_poppins(self):
        backend=CloudJobs(Repo(),Objects(),Queue(),b'k'*32,settings.LIMITS,now=lambda:1000,allow_poppins=True)
        with patch.object(jobs,'start',backend.start):
            response=self.client.post('/convert',headers=AUTH,json={'url':'https://x'})
            self.assertEqual(response.status_code,202)
            self.assertEqual(backend.get(response.json()['job_id'])['font_policy'],'poppins')
    def test_claim_policy_negotiation(self):
        from cloud_state import jobkey, COUNTERS, font_policy_ack
        with patch.dict(os.environ, {'ENABLE_POPPINS_JOBS':'true'}):
            backend=CloudJobs(Repo(),Objects(),Queue(),b'k'*32,settings.LIMITS,now=lambda:1000)
        with patch.object(jobs,'backend',backend):
            jid=backend.start('https://private.example/source.pdf',font_policy='poppins')
            cap=backend.capability(jid)
            headers={'Authorization':'Bearer '+cap}
            path=f'/internal/jobs/{jid}/claim'
            before=backend.repo.get(jobkey(jid)); counters=backend.repo.get(COUNTERS)
            for body in ({}, {'font_policy_protocol':'font-policy-v1'}, {'font_policy_protocol':'other','font_policy_nonce':'b'*32}):
                response=self.client.post(path,headers=headers,json=body)
                self.assertEqual(response.status_code,409)
                self.assertNotIn('private.example',response.text)
                self.assertEqual(backend.repo.get(jobkey(jid)),before)
                self.assertEqual(backend.repo.get(COUNTERS),counters)
            response=self.client.post(path,headers=headers,json={'font_policy_protocol':{'bad':True},'font_policy_nonce':'b'*32})
            self.assertEqual(response.status_code,422)
            self.assertEqual(backend.repo.get(jobkey(jid)),before)
            self.assertEqual(backend.repo.get(COUNTERS),counters)
            response=self.client.post(path,headers=headers,json={'font_policy_protocol':'font-policy-v1','font_policy_nonce':'b'*32})
            self.assertEqual(response.status_code,200)
            claim=response.json()
            self.assertEqual(claim['font_policy'],'poppins')
            self.assertEqual(claim['font_policy_ack'],font_policy_ack(cap,jid,claim['attempt_id'],False,'poppins','b'*32))
    def test_maintenance_requires_allowlisted_google_identity(self):
        with patch.object(cloud_routes,'verify_oauth2_token',side_effect=ValueError):
            self.assertEqual(self.client.post('/internal/maintenance',headers=AUTH).status_code,403)
        with patch.object(cloud_routes,'verify_oauth2_token',return_value={'email_verified':True,'email':'wrong@example.com'}):
            self.assertEqual(self.client.post('/internal/maintenance',headers=AUTH).status_code,403)
        with patch.object(cloud_routes,'verify_oauth2_token',return_value={'email_verified':True,'email':os.environ['MAINTENANCE_IDENTITY']}) as verify:
            self.assertEqual(self.client.post('/internal/maintenance',headers={'Authorization':'Bearer google-test'}).status_code,200)
            self.assertEqual(verify.call_args.kwargs['audience'],os.environ['SERVICE_URL'])
    def test_cloud_rest_mcp_and_source(self):
        self.assertEqual(self.client.get('/health').json(),{'ok':True})
        self.assertEqual(self.client.get('/source').json()['license'],'AGPL-3.0-only')
        self.assertEqual(self.client.post('/mcp',json={}).status_code,401)
        headers=AUTH|{'Content-Type':'application/json','Accept':'application/json, text/event-stream'}
        result=self.client.post('/mcp',headers=headers,json={'jsonrpc':'2.0','id':1,'method':'tools/list'}).json()['result']
        self.assertEqual(sorted(t['name'] for t in result['tools']),['convert_pdf','get_pptx_file','job_status'])
        with patch.object(jobs,'start',side_effect=TooMany('queue full')):
            self.assertEqual(self.client.post('/convert',headers=AUTH,json={'url':'https://x/a.pdf'}).status_code,429)
        with patch.object(jobs,'start',side_effect=Full('The service is full. Try again later.')):
            self.assertEqual(self.client.post('/convert',headers=AUTH,json={'url':'https://x/a.pdf'}).status_code,503)
    def test_mcp_default_obeys_real_gate(self):
        headers=AUTH|{'Content-Type':'application/json','Accept':'application/json, text/event-stream'}
        def call(arguments):
            return self.client.post('/mcp',headers=headers,json={'jsonrpc':'2.0','id':7,'method':'tools/call',
                'params':{'name':'convert_pdf','arguments':arguments}}).json()['result']
        for enabled in (False,True):
            backend=CloudJobs(Repo(),Objects(),Queue(),b'k'*32,settings.LIMITS,now=lambda:1000,allow_poppins=enabled)
            with patch.object(jobs,'start',backend.start),patch.object(jobs,'get',backend.get):
                result=call({'url':'https://x','wait_seconds':0})
                self.assertEqual(result['isError'],not enabled)
                if enabled:self.assertEqual(backend.get(result['structuredContent']['job_id'])['font_policy'],'poppins')
                else:self.assertFalse(backend.repo.active())
                preserve=call({'url':'https://x','wait_seconds':0,'font_policy':'preserve'})
                self.assertFalse(preserve['isError'])
                self.assertEqual(backend.get(preserve['structuredContent']['job_id'])['font_policy'],'preserve')
    def test_mcp_font_policy_validation_and_forwarding(self):
        headers=AUTH|{'Content-Type':'application/json','Accept':'application/json, text/event-stream'}
        def call(arguments):
            return self.client.post('/mcp', headers=headers, json={'jsonrpc':'2.0','id':2,'method':'tools/call',
                'params':{'name':'convert_pdf','arguments':arguments}}).json()['result']
        with patch.object(jobs,'start',return_value='a'*12) as start, patch.object(jobs,'get',return_value={'job_id':'a'*12,'state':'queued','created':'now'}):
            self.assertTrue(call({'url':'https://x','font_policy':'bad'})['isError'])
            start.assert_not_called()
            self.assertFalse(call({'url':'https://x','wait_seconds':0,'font_policy':'poppins'})['isError'])
            self.assertEqual(start.call_args.kwargs['font_policy'],'poppins')
            self.assertFalse(call({'url':'https://x','wait_seconds':0})['isError'])
            self.assertEqual(start.call_args.kwargs['font_policy'],'poppins')
            self.assertFalse(call({'url':'https://x','wait_seconds':0,'font_policy':'preserve'})['isError'])
            self.assertEqual(start.call_args.kwargs['font_policy'],'preserve')
    def test_done_view_hides_credentials_and_bounds_expiry(self):
        jid=self.backend.start('https://source.example/a.pdf');c=self.backend.claim(jid,self.backend.capability(jid))
        uri=self.backend.upload(jid,c['attempt_id'],c['credential'],3);self.backend.objects.upload(uri,b'PKx')
        self.backend.finish(jid,c['attempt_id'],c['credential'],{'pages':1},'file.pptx')
        response=self.client.get('/jobs/'+jid,headers=AUTH)
        self.assertEqual(response.status_code,200);value=response.json()
        self.assertNotIn('url',value);self.assertNotIn('credential',response.text);self.assertIn('generation=',value['pptx_url'])
        self.assertEqual(value['links_expire_in'],'900 seconds')
        self.assertEqual(self.client.get(f'/files/{jid}/file.pptx',headers=AUTH).content,b'PKx')
        HTTP.clock=value['expires_at']
        self.assertEqual(self.client.get('/jobs/'+jid,headers=AUTH).status_code,404)
        self.assertEqual(self.client.get(f'/files/{jid}/file.pptx',headers=AUTH).status_code,404)
    def test_exception_does_not_echo_secret_url(self):
        with patch.object(jobs,'get',side_effect=RuntimeError('https://storage.invalid/?upload_id=private-test')):
            response=self.client.get('/jobs/'+'a'*12,headers=AUTH)
            self.assertEqual(response.status_code,503);self.assertNotIn('private-test',response.text)

    def test_ui_page_is_public_static_and_does_not_leak_token(self):
        response=self.client.get('/ui')
        self.assertEqual(response.status_code,200)
        self.assertIn('text/html',response.headers['content-type'])
        self.assertEqual(response.headers.get('cache-control'),'no-store')
        self.assertEqual(response.headers.get('x-frame-options'),'DENY')
        self.assertIn('Convert to PowerPoint',response.text)
        self.assertNotIn('0'*24,response.text)


if __name__=='__main__':unittest.main()
