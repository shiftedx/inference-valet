"""Real loopback HTTP: fixed diagnostics, unchanged errors and streams, no GPU."""
import valet_test_env  # isolates config and state; keep first
import contextlib
import gc
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from ai_provider import make_server
from ai_provider_runtime import ProfileRouter, ProfileUnavailable

SECRET = "private-prompt-image-credential-fixture"

class Backend(BaseHTTPRequestHandler):
    def log_message(self, *_): pass
    def do_POST(self):
        self.rfile.read(int(self.headers['Content-Length']))
        self.server.correlation = self.headers.get('X-Valet-Request-ID')
        self.send_response(503)
        self.send_header('Content-Type', self.server.content_type)
        self.send_header('Retry-After', '15')
        self.end_headers()
        self.wfile.write(self.server.body)

class ServiceDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        gc.collect()
        self.events = []
        self.profile = dict(label='Fixture',context=65536,slots=1,engine='strata',model='native')
        self.backend = self.start(ThreadingHTTPServer(('127.0.0.1',0),Backend))
        self.backend.content_type='application/json'
        self.backend.body=json.dumps({'error':{'code':'gaming_busy','message':SECRET}}).encode()
        self.router=ProfileRouter(lambda _: 'fixture')
        self.api=self.start(make_server('fixture-token',lambda: {'fixture':self.profile},lambda _: 'fixture',
            router=self.router,port=0,backend_port=self.backend.server_port,
            diagnostics=lambda *a,**kw:self.events.append((a,kw))))
    def start(self,s):
        threading.Thread(target=s.serve_forever,kwargs={'poll_interval':.01},daemon=True).start()
        self.addCleanup(s.server_close);self.addCleanup(s.shutdown)
        return s
    def post(self):
        req=Request(f'http://127.0.0.1:{self.api.server_port}/v1/chat/completions',
            headers={'Authorization':'Bearer fixture-token','X-Valet-Request-ID':SECRET},
            data=json.dumps({'model':'fixture','messages':[{'role':'user','content':SECRET}]}).encode())
        try:
            with urlopen(req,timeout=3) as r:return r.status,dict(r.headers),r.read()
        except HTTPError as e:return e.code,dict(e.headers),e.read()
    def test_backend_503_preserves_body_retry_and_correlation(self):
        status,headers,body=self.post()
        self.assertEqual(status,503);self.assertEqual(body,self.backend.body)
        self.assertEqual(headers['Retry-After'],'15')
        args,event=self.events[-1]
        self.assertEqual(args[0],'provider_service_failure')
        self.assertEqual(event['origin'],'backend');self.assertEqual(event['reason'],'gaming_busy')
        self.assertEqual(event['request_id'],headers['X-Request-ID'])
        self.assertEqual(self.backend.correlation,event['request_id'])
        self.assertEqual(event['profile_id'],'fixture');self.assertEqual(event['backend'],'strata')
        self.assertGreater(event['body_bytes_received'],0)
        self.assertNotIn(SECRET,json.dumps(self.events));self.assertNotIn('fixture-token',json.dumps(self.events))
        self.assertEqual(self.router.inflight,0)
    def test_stream_503_is_observed_without_consuming_or_rewriting(self):
        self.backend.content_type='text/event-stream'
        self.backend.body=b'event: error\ndata: {"error": "opaque"}\n\n'
        status,headers,body=self.post()
        self.assertEqual(status,503);self.assertEqual(body,self.backend.body)
        self.assertEqual(self.events[-1][1]['reason'],'backend_http_503')
    def test_all_router_failure_codes_are_recorded_and_response_preserved(self):
        for code in ('model_wait_timeout','backend_changed','profile_inactive','model_load_failed'):
            @contextlib.contextmanager
            def reject(*_, **__):
                raise ProfileUnavailable(code,'Fixture rejection')
                yield
            self.router.use=reject
            status,headers,body=self.post()
            self.assertEqual(status,503);self.assertEqual(json.loads(body)['error']['code'],code)
            self.assertEqual(self.events[-1][1]['reason'],code)
            self.assertEqual(self.events[-1][1]['origin'],'valet')
    def test_unrecognized_backend_error_uses_fixed_reason_only(self):
        self.backend.body=json.dumps({'error':{'code':SECRET,'message':SECRET}}).encode()
        status,headers,body=self.post()
        self.assertEqual(status,503);self.assertEqual(body,self.backend.body)
        self.assertEqual(self.events[-1][1]['reason'],'backend_unclassified')
        self.assertNotIn(SECRET,json.dumps(self.events))

    def test_diagnostic_failure_does_not_change_http_error(self):
        self.events=None
        status,headers,body=self.post()
        self.assertEqual(status,503);self.assertEqual(body,self.backend.body)
        self.assertEqual(self.router.inflight,0)

if __name__=='__main__':unittest.main()
