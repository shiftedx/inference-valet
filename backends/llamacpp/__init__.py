"""llama.cpp ``llama-server.exe`` with GGUF models and fixed per-slot contexts."""
import pathlib

from backends._frontend import shared_pool_label
from backends.base import HOST, PORT, Backend, Launch, flag_value, int_option, write_secret


RESERVED = {'--model', '-m', '--model-url', '-mu', '--hf-repo', '-hf', '--hf-file', '-hff',
            '--host', '--port', '--ctx-size', '-c', '--parallel', '-np', '--alias', '-a',
            '--api-key', '--api-key-file', '--config', '--kv-unified', '-kvu',
            '--no-kv-unified', '-no-kvu', '--kv-unified-per-slot', '--slots', '--no-slots',
            '--models-dir', '--models-preset', '--models-autoload', '--models-max',
            '--rpc', '--rpc-server', '--sleep-idle-seconds'}
DRAFT_FLAGS = {'--spec-draft-model', '--model-draft', '-md'}


def observe(started):
    from backends.llamacpp.metrics import observe_owned
    return observe_owned(started)


class LlamaCpp(Backend):
    NAME = 'llamacpp'
    LABEL = 'llama.cpp'
    EXECUTABLE = 'llama-server.exe'
    ARTIFACT_SUFFIXES = ('.gguf',)
    RESERVED_ARGS = frozenset(RESERVED)
    RESPONSES = True
    STRUCTURED_OUTPUT = 'grammar'
    TOOL_CALLING = True
    performance_observer = staticmethod(observe)

    def validate(self, entry):
        args = entry.get('args', [])
        if not isinstance(args, list) or any(not isinstance(a, str) or a.partition('=')[0] in RESERVED for a in args):
            raise ValueError('llama.cpp args must not override model, listener, context, slots or authentication')

    def label(self, entry, context, slots):
        return shared_pool_label(entry, context, slots)

    def verify_assets(self, profile):
        # A missing draft must fail before the current model is stopped.
        args = profile.get('args', [])
        has_draft = draft_required = False
        for i, arg in enumerate(args):
            flag = arg.partition('=')[0]
            if flag == '--chat-template-file':
                path = pathlib.Path(flag_value(args, i))
                if not path.is_absolute() or not path.is_file():
                    raise ValueError('Missing llama.cpp chat template; use an existing absolute path')
            if flag == '--spec-type':
                draft_required = draft_required or 'draft-dflash' in flag_value(args, i).split(',')
            if flag in DRAFT_FLAGS:
                path = pathlib.Path(flag_value(args, i))
                if not path.is_absolute() or not path.is_file():
                    raise ValueError('Missing llama.cpp draft model; use an existing absolute path')
                has_draft = True
        if draft_required and not has_draft:
            raise ValueError('DFlash requires a local llama.cpp draft model')

    def command(self, profile):
        return command(profile)

    def credentials(self, profile, secret, state_dir):
        if '\n' in secret or '\r' in secret or secret.startswith('#'):
            raise ValueError('Valet token cannot contain newlines or start with #')
        path = write_secret(state_dir, secret + '\n')
        return Launch(['--api-key-file', str(path)], files=[path])

    def matching_record(self, record, cmdline):
        # Records written before backend names were stored hold only the executable and model.
        return (len(cmdline) >= 3 and cmdline[1] == '--model'
                and pathlib.Path(cmdline[2]).resolve() == pathlib.Path(record['artifact']).resolve())

    def matching_profile(self, record, profile, cmdline):
        return self.matching_record(record, cmdline) and matching_command(cmdline, profile)

    def ready(self, profile, fetch):
        props = fetch('/props')
        models = fetch('/v1/models')
        defaults = props.get('default_generation_settings') or {}
        return (fetch('/health').get('status') == 'ok' and
                not props.get('is_sleeping', False) and
                props.get('total_slots') == profile['slots'] and
                defaults.get('n_ctx') == profile['context'] and
                any(m.get('id') == profile['model'] for m in models.get('data', [])))

    def telemetry(self, fetch, sample):
        from backends.llamacpp.metrics import History, SlotRates
        state = sample['state']
        rates, history = state.setdefault('rates', SlotRates()), state.setdefault('history', History())
        props, slots = fetch('/props'), fetch('/slots')
        listener = sample['listener']
        return adapt(props, slots, rates.sample(sample['identity'], slots, sample['sampled']),
                     history.read((listener.pid, listener.create_time())))

    def metadata(self, key, profile, store, ceiling):
        limit = int_option(profile.get('args') or [], '--n-predict')
        return dict(default_max_output_tokens=min(limit, ceiling) if limit else None)


def command(profile):
    # Fixed per-slot contexts avoid advertising a divided/shared pool as a per-request limit.
    return [str(profile['exe']), '--model', str(profile['artifact']),
            '--host', HOST, '--port', str(PORT),
            '--ctx-size', str(profile['context'] * profile['slots']),
            '--parallel', str(profile['slots']), '--no-kv-unified',
            '--alias', profile['model'], '--slots', *profile.get('args', [])]


def matching_command(actual, profile):
    if len(actual) >= 2 and actual[-2] == '--api-key-file':
        actual = actual[:-2]
    expected = command(profile)
    return (len(actual) == len(expected) and
            pathlib.Path(actual[0]).resolve() == pathlib.Path(expected[0]).resolve() and
            pathlib.Path(actual[2]).resolve() == pathlib.Path(expected[2]).resolve() and
            actual[1:2] == expected[1:2] and actual[3:] == expected[3:])


def adapt(props, slots, rates=None, requests=()):
    """Use public slot state only; do not retain prompts or request parameters."""
    if not isinstance(props, dict) or not isinstance(slots, list):
        raise ValueError('Unsupported llama.cpp status schema')
    context = (props.get('default_generation_settings') or {}).get('n_ctx')
    capacity = props.get('total_slots')
    if type(context) is not int or context < 1 or type(capacity) is not int or capacity < 1:
        raise ValueError('Missing llama.cpp capacity')
    rows = []
    rates = rates or {}
    for row in slots:
        active = row.get('is_processing') is True
        prompt = row.get('n_prompt_tokens') or 0
        processed = row.get('n_prompt_tokens_processed') or 0
        read = processed + (row.get('n_prompt_tokens_cache') or 0)
        next_tokens = row.get('next_token') or []
        generated = (next_tokens[0].get('n_decoded') or 0) if next_tokens else 0
        phase = 'generating' if active and generated else 'reading' if active else 'idle'
        speed = rates.get(row.get('id'), {})
        rows.append(dict(slot=row.get('id', len(rows)), state=phase,
                         prompt_tokens=read if active else None,
                         prompt_read=processed if active else None,
                         generated=generated if active else None,
                         tok_s=speed.get('tok_s') if phase == 'generating' else None,
                         prefill_tok_s=speed.get('prefill_tok_s') if phase == 'reading' else None,
                         held_tokens=prompt if not active else None))
    running = sum(row['state'] != 'idle' for row in rows)
    state = 'generating' if any(row['state'] == 'generating' for row in rows) else 'reading' if running else 'idle'
    def total_rate(phase, key):
        values = [row[key] for row in rows if row['state'] == phase]
        return sum(values) if values and all(value is not None for value in values) else None
    # Queue depth is not reported by /slots. Rates are measured counter deltas.
    metrics = dict(engine=dict(max_context=context, batch_slots=capacity, images=False),
                   requests=list(requests),
                   live=dict(state=state, slots=rows, running=running, queued=None,
                             tok_s=total_rate('generating', 'tok_s'),
                             prefill_tok_s_mean=total_rate('reading', 'prefill_tok_s'),
                             prompt_read=sum(row['prompt_read'] or 0 for row in rows if row['state'] == 'reading') if state == 'reading' else None,
                             generated=sum(row['generated'] or 0 for row in rows if row['state'] == 'generating') if state == 'generating' else None))
    status = dict(loaded=not props.get('is_sleeping', False), context=dict(native=context), concurrency=dict(serving=capacity),
                  vision=dict(enabled=False))
    return metrics, status


backend = LlamaCpp()
