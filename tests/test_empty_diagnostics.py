import valet_test_env  # isolates config and state; keep first
import gc,json,threading,unittest
from unittest.mock import patch,Mock
import http.client
from types import SimpleNamespace
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.request import Request,urlopen
from ai_provider import make_server
from ai_http_diagnostics import ResponseShape
SECRET='fixture-prompt-image-tool-credential'
def chat(delta,finish=None):return {'choices':[{'index':0,'delta':delta,'finish_reason':finish}]}
def sse(*items):return b''.join(b'data: '+(x.encode() if isinstance(x,str) else json.dumps(x).encode())+b'\n\n' for x in items)
class Backend(BaseHTTPRequestHandler):
 def log_message(self,*_):pass
 def do_POST(self):
  self.rfile.read(int(self.headers['Content-Length']));self.send_response(200);self.send_header('Content-Type',self.server.kind)
  if self.server.broken:self.send_header('Transfer-Encoding','chunked')
  self.end_headers();body=self.server.body
  self.wfile.write(('%x\r\n'%len(body)).encode()+body+b'\r\nNOTHEX\r\n' if self.server.broken else body)
class EmptyDiagnosticsTests(unittest.TestCase):
 def setUp(self):
  gc.collect();self.events=[];self.backend=self.start(ThreadingHTTPServer(('127.0.0.1',0),Backend));self.backend.broken=False;self.backend.kind='text/event-stream'
  profiles={'fixture':dict(label='fixture',engine='strata',model='native',context=262144,slots=1)}
  self.provider=self.start(make_server('fixture-key',lambda:profiles,lambda _:'fixture',port=0,backend_port=self.backend.server_port,diagnostics=lambda *a,**kw:self.events.append((a,kw))))
 def start(self,s):
  threading.Thread(target=s.serve_forever,kwargs={'poll_interval':.01},daemon=True).start();self.addCleanup(s.server_close);self.addCleanup(s.shutdown);return s
 def post(self):
  req=Request(f'http://127.0.0.1:{self.provider.server_port}/v1/chat/completions',data=json.dumps({'model':'fixture','messages':[{'role':'user','content':SECRET}],'stream':True}).encode(),headers={'Authorization':'Bearer fixture-key'})
  with urlopen(req,timeout=3) as r:return r.status,dict(r.headers),r.read()
 def event(self):
  self.assertEqual(len(self.events),1);a,d=self.events[0];self.assertEqual(a[0],'provider_response_anomaly');self.assertNotIn(SECRET,json.dumps(self.events));self.assertNotIn('fixture-key',json.dumps(self.events));return d
 def test_reasoning_only_stream_keeps_wire_and_reports_counts(self):
  self.backend.body=sse(chat({'reasoning_content':SECRET}),chat({},'stop'),'[DONE]');status,headers,body=self.post();self.assertEqual(status,200);self.assertIn(SECRET.encode(),body)
  d=self.event();self.assertEqual(d['reason'],'reasoning_only');self.assertEqual(d['request_id'],headers['X-Request-ID']);self.assertEqual(d['response_shape']['reasoning_chars'],len(SECRET));self.assertEqual(d['response_shape']['visible_chars'],0)
 def test_early_stream_eof_after_200(self):
  self.backend.body=sse(chat({'role':'assistant'}));self.assertEqual(self.post()[0],200);self.assertEqual(self.event()['reason'],'incomplete_stream')
 def test_midstream_upstream_exception(self):
  class Broken:
   status=200
   def getheader(self,key,default=None):return 'text/event-stream' if key=='Content-Type' else default
   def getheaders(self):return []
   def __iter__(self):
    yield sse(chat({'reasoning_content':SECRET}))
    raise ConnectionResetError(SECRET)
  original=http.client.HTTPConnection;connection=Mock();connection.getresponse.return_value=Broken()
  def connect(host,port=None,**kwargs):
   return connection if port==self.backend.server_port else original(host,port,**kwargs)
  with patch('ai_provider.http',SimpleNamespace(client=SimpleNamespace(HTTPConnection=connect,HTTPException=http.client.HTTPException))):self.assertEqual(self.post()[0],200)
  d=self.event();self.assertEqual(d['reason'],'upstream_stream_interrupted');self.assertEqual(d['failure_phase'],'upstream_read')
 def test_nonstream_reasoning_only(self):
  self.backend.kind='application/json';self.backend.body=json.dumps({'choices':[{'message':{'content':None,'reasoning_content':SECRET},'finish_reason':'stop'}]}).encode();self.assertEqual(self.post()[0],200);self.assertEqual(self.event()['reason'],'reasoning_only')
 def test_empty_stream(self):
  self.backend.body=sse(chat({},'stop'),'[DONE]');self.post();self.assertEqual(self.event()['reason'],'empty_response')
 def test_valid_tool_stream_is_not_empty(self):
  self.backend.body=sse(chat({'tool_calls':[{'index':0,'function':{'name':'read','arguments':SECRET}}]}),chat({},'tool_calls'),'[DONE]');self.post();self.assertEqual(self.events,[])
 def test_valid_content_is_not_logged(self):
  self.backend.body=sse(chat({'content':SECRET}),chat({},'stop'),'[DONE]');self.post();self.assertEqual(self.events,[])
 def test_error_event_is_sanitized(self):
  self.backend.body=sse({'error':{'message':SECRET}},'[DONE]');self.post();self.assertEqual(self.event()['reason'],'backend_error_event')
 def test_malformed_event_counted(self):
  self.backend.body=sse(SECRET,'[DONE]');self.post();self.assertEqual(self.event()['response_shape']['malformed_events'],1)
 def test_diagnostic_failure_does_not_change_reply(self):
  self.events=None;self.backend.body=sse(chat({},'stop'),'[DONE]');self.assertEqual(self.post()[0],200)
class ShapeTests(unittest.TestCase):
 def test_anthropic_thinking_only(self):
  s=ResponseShape('/v1/messages');s.event({'type':'content_block_delta','delta':{'thinking':SECRET}});s.event({'type':'message_delta','delta':{'stop_reason':'end_turn'}});s.event({'type':'message_stop'});self.assertEqual(s.anomaly(True),'reasoning_only')
 def test_anthropic_tools(self):
  s=ResponseShape('/v1/messages');s.event({'type':'content_block_start','index':0,'content_block':{'type':'tool_use','name':SECRET}});s.event({'type':'message_delta','delta':{'stop_reason':'tool_use'}});s.event({'type':'message_stop'});self.assertIsNone(s.anomaly(True))
 def test_responses_snapshot_not_counted_twice(self):
  s=ResponseShape('/v1/responses');s.event({'type':'response.reasoning_summary_text.delta','delta':SECRET});s.event({'type':'response.completed','response':{'output':[{'type':'reasoning','summary':[{'text':SECRET}]}]}});self.assertEqual(s.anomaly(True),'reasoning_only');self.assertEqual(s.summary()['reasoning_chars'],len(SECRET));self.assertNotIn(SECRET,json.dumps(s.summary()))
 def test_responses_tool_indices_counted_once(self):
  s=ResponseShape('/v1/responses')
  for kind in ['response.output_item.added','response.output_item.done']:s.event({'type':kind,'output_index':0,'item':{'type':'function_call','arguments':SECRET}})
  s.event({'type':'response.completed','response':{'output':[]}});self.assertIsNone(s.anomaly(True));self.assertEqual(s.summary()['tool_calls'],1)
 def test_bounded_tool_count_and_safe_finish_labels(self):
  s=ResponseShape('/v1/chat/completions')
  for i in range(1000):s.tool(i);s.finish(SECRET+str(i))
  self.assertEqual(len(s.tools),128);self.assertEqual(s.summary()['finish_reasons'],['other']);self.assertNotIn(SECRET,json.dumps(s.summary()))
 def test_refusal_counts_as_result(self):
  s=ResponseShape('/v1/chat/completions');s.event({'choices':[{'message':{'refusal':SECRET},'finish_reason':'stop'}]},False);self.assertIsNone(s.anomaly(False))
 def test_client_failure_distinct(self):
  self.assertEqual(ResponseShape('/v1/chat/completions').anomaly(True,'downstream_write'),'client_write_failed')
if __name__=='__main__':unittest.main()
