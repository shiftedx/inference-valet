"""Classify service failures without retaining backend error text or request data."""

ERROR_CODES = frozenset({
    'gaming_busy', 'queue_full', 'server_draining', 'admission_full',
    'model_wait_timeout', 'backend_changed', 'profile_inactive', 'model_load_failed',
    'metrics_unavailable', 'backend_unavailable', 'server_error',
})


def error_reason(body):
    error = body.get('error') if isinstance(body, dict) else None
    if not isinstance(error, dict):
        return 'backend_unclassified'
    code = error.get('code')
    if isinstance(code, str) and code in ERROR_CODES and code not in ('server_error', 'gaming_busy'):
        return code
    # Read only to select a fixed label. Text itself never reaches diagnostics.
    message = error.get('message')
    message = message.casefold() if isinstance(message, str) else ''
    for fragment, reason in (
        ('game state unknown', 'game_state_unknown'),
        ('guard unavailable', 'guard_unavailable'),
        ('gaming cooldown', 'gaming_cooldown'),
        ('gaming busy', 'game_detected'),
        ('load retry cooldown', 'load_retry_cooldown'),
        ('gpu workload busy', 'gpu_busy'),
        ('vram', 'vram_headroom'),
        ('available ram', 'ram_headroom'),
        ('commit headroom', 'ram_headroom'),
        ('resource state unknown', 'resource_unknown'),
        ('engine is starting', 'engine_starting'),
        ('engine stopped', 'engine_stopped'),
        ('engine is unavailable', 'engine_unavailable'),
        ('image encoder', 'vision_unavailable'),
        ('vision encoder', 'vision_unavailable'),
    ):
        if fragment in message:
            return reason
    return 'gaming_busy' if code == 'gaming_busy' else 'backend_unclassified'


class ResponseShape:
    """Bounded counts and fixed protocol labels; never retain text or tool arguments."""
    FINISHES = frozenset({'stop','length','tool_calls','function_call','content_filter',
                         'end_turn','max_tokens','tool_use','stop_sequence','pause_turn','refusal'})

    def __init__(self, path):
        self.protocol = 'chat' if path.endswith('/chat/completions') else 'messages' if path.endswith('/messages') else 'responses'
        self.visible_chars = self.reasoning_chars = self.refusal_chars = 0
        self.tools = set()
        self.tool_overflow = False
        self.finishes = set()
        self.terminal = False
        self.error_events = self.parse_errors = self.wire_bytes = 0

    def finish(self, value):
        if value is not None:
            self.finishes.add(value if isinstance(value,str) and value in self.FINISHES else 'other')

    def tool(self, index=0, choice=0):
        if type(index) is not int or type(choice) is not int:index=choice=0
        if len(self.tools)<128:self.tools.add((choice,index))
        else:self.tool_overflow=True

    def text(self, value, kind='visible'):
        if isinstance(value,str):
            field={'visible':'visible_chars','reasoning':'reasoning_chars','refusal':'refusal_chars'}[kind]
            setattr(self,field,getattr(self,field)+len(value))

    def blocks(self, blocks):
        if not isinstance(blocks,list):return
        for i,block in enumerate(blocks):
            if not isinstance(block,dict):continue
            kind=block.get('type')
            if kind in ('text','output_text'):self.text(block.get('text'))
            elif kind in ('thinking','reasoning'):self.text(block.get('thinking') or block.get('text'),'reasoning')
            elif kind in ('tool_use','function_call'):self.tool(i)
            elif kind=='refusal':self.text(block.get('refusal'),'refusal')

    def event(self, value, streaming=True):
        if not isinstance(value,dict):return
        if value.get('error'):self.error_events+=1
        kind=value.get('type')
        if self.protocol=='chat':
            choices=value.get('choices')
            if not isinstance(choices,list):return
            for ci,choice in enumerate(choices):
                if not isinstance(choice,dict):continue
                self.finish(choice.get('finish_reason'))
                msg=choice.get('delta' if streaming else 'message') or {}
                if not isinstance(msg,dict):continue
                self.text(msg.get('content'));self.blocks(msg.get('content'))
                self.text(msg.get('reasoning_content') or msg.get('reasoning'),'reasoning')
                self.text(msg.get('refusal'),'refusal')
                calls=msg.get('tool_calls')
                if isinstance(calls,list):
                    for ti,call in enumerate(calls):
                        if isinstance(call,dict):self.tool(call.get('index',ti),ci)
                if isinstance(msg.get('function_call'),dict):self.tool(0,ci)
        elif self.protocol=='messages':
            if not streaming:
                self.blocks(value.get('content'));self.finish(value.get('stop_reason'));return
            if kind=='content_block_start':
                block=value.get('content_block') or {}
                if isinstance(block,dict) and block.get('type')=='tool_use':self.tool(value.get('index',0))
                else:self.blocks([block])
            elif kind=='content_block_delta':
                delta=value.get('delta') or {}
                if isinstance(delta,dict):
                    self.text(delta.get('text'));self.text(delta.get('thinking'),'reasoning')
            elif kind=='message_delta':
                delta=value.get('delta') or {}
                if isinstance(delta,dict):self.finish(delta.get('stop_reason'))
            elif kind=='message_stop':self.terminal=True
            elif kind=='error':self.error_events+=1
        else:
            if kind=='response.output_text.delta':self.text(value.get('delta'))
            elif kind in ('response.reasoning_text.delta','response.reasoning_summary_text.delta'):
                self.text(value.get('delta'),'reasoning')
            elif kind in ('response.output_item.added','response.output_item.done'):
                item=value.get('item') or {}
                if isinstance(item,dict) and item.get('type')=='function_call':self.tool(value.get('output_index',0))
            response=value.get('response') if streaming else value
            if kind in ('response.completed','response.failed','response.incomplete'):
                self.terminal=True;self.finish('stop' if kind=='response.completed' else 'other')
                if kind=='response.failed':self.error_events+=1
            if isinstance(response,dict):
                output=response.get('output')
                if isinstance(output,list):
                    # Terminal snapshots duplicate deltas. Fall back only for fields with no deltas.
                    fallback=ResponseShape('/v1/responses')
                    for i,item in enumerate(output):
                        if not isinstance(item,dict):continue
                        if item.get('type')=='function_call':fallback.tool(i)
                        elif item.get('type')=='reasoning':
                            for block in item.get('summary') or []:
                                if isinstance(block,dict):fallback.text(block.get('text'),'reasoning')
                        else:fallback.blocks(item.get('content'))
                    if not self.visible_chars:self.visible_chars=fallback.visible_chars
                    if not self.reasoning_chars:self.reasoning_chars=fallback.reasoning_chars
                    if not self.refusal_chars:self.refusal_chars=fallback.refusal_chars
                    if not self.tools:self.tools=fallback.tools
                if not streaming:self.finish('stop' if response.get('status')=='completed' else 'other')

    def summary(self):
        return dict(protocol=self.protocol,visible_chars=self.visible_chars,reasoning_chars=self.reasoning_chars,
                    refusal_chars=self.refusal_chars,tool_calls=len(self.tools),tool_count_capped=self.tool_overflow,
                    finish_reasons=sorted(self.finishes),terminal_seen=self.terminal,
                    error_events=self.error_events,malformed_events=self.parse_errors,upstream_bytes=self.wire_bytes)

    def anomaly(self, streaming, failure_phase=None):
        if failure_phase:return 'client_write_failed' if failure_phase=='downstream_write' else 'upstream_stream_interrupted'
        if self.error_events:return 'backend_error_event'
        if streaming and (not self.terminal or not self.finishes):return 'incomplete_stream'
        if not (self.visible_chars or self.tools or self.refusal_chars):
            return 'reasoning_only' if self.reasoning_chars else 'empty_response'
        return None
