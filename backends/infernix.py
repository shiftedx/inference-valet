"""Infernix ``infernix-serve.exe``: one shared KV pool across slots, grammar-constrained output."""
import json
import pathlib

from backends._frontend import shared_pool_label
from backends.base import HOST, PORT, Backend, Launch, int_option, ratio, write_secret


class Infernix(Backend):
    NAME = 'infernix'
    LABEL = 'Infernix'
    EXECUTABLE = 'infernix-serve.exe'
    RESPONSES = True
    STRUCTURED_OUTPUT = 'grammar'
    TOOL_CALLING = True
    STRICT_TOOL_SCHEMA = True
    ANTHROPIC_OUTPUT_FORMAT = False

    def label(self, entry, context, slots):
        return shared_pool_label(entry, context, slots)

    def command(self, profile):
        return [str(profile['exe']), str(profile['artifact']), '--host', HOST, '--port', str(PORT),
                '--max-context', str(profile['context']), '--max-concurrency', str(profile['slots']),
                '--model-id', profile['model'], *profile['args']]

    def credentials(self, profile, secret, state_dir):
        path = write_secret(state_dir, f'api-key = {json.dumps(secret)}\n', '.toml')
        return Launch(['--config', str(path)], files=[path])

    def matching_record(self, record, cmdline):
        # Records written before backend names were stored hold only the executable and model.
        return len(cmdline) > 1 and pathlib.Path(cmdline[1]).resolve() == pathlib.Path(record['artifact']).resolve()

    def matching_profile(self, record, profile, cmdline):
        if not self.matching_record(record, cmdline) or '--model-id' not in cmdline:
            return False
        tail = cmdline[cmdline.index('--model-id') + 2:]
        if len(tail) >= 2 and tail[-2] == '--config':
            tail = tail[:-2]  # Auth-only file created by the native wrapper.
        return tail == profile.get('args', [])

    def capacity(self, fetch, profile):
        metrics = fetch('/metrics?format=json')
        engine = metrics.get('engine') or {}
        return engine, metrics.get('schema') == 'infernix.telemetry/1' and engine.get('model') == profile['model']

    def serving(self, profile, fetch):
        engine, matching = self.capacity(fetch, profile)
        return (matching and engine.get('max_context') == profile['context']
                and engine.get('max_concurrency') == profile['slots'] and fetch('/health').get('status') == 'ok')

    def telemetry(self, fetch, sample):
        return adapt_infernix(fetch('/metrics?format=json'))

    def metadata(self, key, profile, store, ceiling):
        args = profile.get('args') or []
        limit = int_option(args, '--default-max-tokens')
        return dict(kv_shared=True, kv_cache_tokens=int_option(args, '--kv-capacity'), kv_cache_tokens_per_slot=None,
                supports_vision='--vision' in args, default_max_output_tokens=min(limit, ceiling) if limit else None)


def adapt_infernix(metrics):
    """Translate Infernix's JSON telemetry to the panel's shared counters."""
    if metrics.get('schema')!='infernix.telemetry/1':
        raise ValueError('Unsupported Infernix telemetry schema')
    live=dict(metrics.get('live') or {})
    engine=metrics.get('engine') or {}
    active=live.get('active') or []
    phases={'prefill':'reading','decode':'generating'}
    slots=[]
    for row in active:
        phase=row.get('phase')
        read=row.get('processed_tokens') or 0
        used=(row.get('prompt_tokens') or 0) if phase=='decode' else read
        slots.append(dict(slot=len(slots),state=phases.get(phase,phase or 'unknown'),
                prompt_tokens=used,generated=row.get('output_tokens')))
    live.update(slots=slots,queued=live.get('waiting'),
                generated=sum(row.get('output_tokens') or 0 for row in active) if active else None)
    reading=[row for row in active if row.get('phase')=='prefill']
    if reading:
        live.update(prompt_read=sum(row.get('processed_tokens') or 0 for row in reading),
                prompt_total=sum(row.get('prompt_tokens') or 0 for row in reading))
    requests=[]
    for row in metrics.get('requests') or []:
        converted=dict(row)
        # Infernix's hit_rate measures prefix reuse, rather than expert residency.
        converted['hit_rate']=ratio(row.get('expert_hits'),row.get('expert_lookups'))
        requests.append(converted)
    return {**metrics,'live':live,'requests':requests}, {
                'loaded':True,'context':{'native':engine.get('max_context')},
                'concurrency':{'serving':engine.get('max_concurrency')},
    }


backend = Infernix()
