"""NInferEZ ``ninfer-serve.exe``: the Infernix command line, ``/stats`` telemetry, no token forwarding."""
from backends.base import number, ratio
from backends.infernix import Infernix


class NInfer(Infernix):
    NAME = 'ninfer'
    LABEL = 'NInferEZ'
    EXECUTABLE = 'ninfer-serve.exe'
    AUTH = 'unsupported'
    RESPONSES = False
    STRUCTURED_OUTPUT = None
    TOOL_CALLING = None
    STRICT_TOOL_SCHEMA = None
    ANTHROPIC_OUTPUT_FORMAT = None

    def validate(self, entry):
        if entry.get('auth'):
            raise ValueError("Valet token forwarding requires Infernix's TOML configuration support")
        super().validate(entry)

    def capacity(self, fetch, profile):
        stats = fetch('/stats')
        models = fetch('/v1/models')
        matching = any(row.get('id') == profile['model'] for row in models.get('data', []))
        return stats.get('capacity') or {}, stats.get('object') == 'ninfer.stats' and matching

    def telemetry(self, fetch, sample):
        stats = fetch('/stats')
        previous = sample['state'].get('previous')
        result = adapt_ninfer_stats(stats, previous[1] if previous and previous[0] == sample['identity'] else None)
        sample['state']['previous'] = (sample['identity'], stats)
        return result


def adapt_ninfer_stats(stats, previous=None):
    """Use interval counter deltas from NInferEZ, which exposes no request history."""
    if stats.get('object')!='ninfer.stats':
        raise ValueError('Unsupported NInfer stats schema')
    requests=stats.get('requests') or {}
    capacity=stats.get('capacity') or {}
    previous=previous or {}
    current_time=number(stats.get('uptime_seconds'))
    previous_time=number(previous.get('uptime_seconds'))
    elapsed=current_time-previous_time if current_time is not None and previous_time is not None else None

    def speed(counter):
        current=number((stats.get('counters') or {}).get(counter))
        old=number((previous.get('counters') or {}).get(counter))
        return ratio(current-old,elapsed) if current is not None and old is not None and current>=old else None

    state='generating' if requests.get('decode_ready') else 'reading' if requests.get('prefilling') else 'idle'
    live=dict(state=state,running=requests.get('running'),queued=requests.get('waiting'),
                decode_ready=requests.get('decode_ready'),tok_s=speed('committed_decode_tokens'),
                prefill_tok_s_mean=speed('computed_prefill_tokens'))
    return dict(live=live,engine=capacity),dict(
                loaded=True,context={'native':capacity.get('max_context')},
                concurrency={'serving':capacity.get('max_concurrency')})


backend = NInfer()
