"""Shared pieces for engines served by a Python frontend that spawns the native engine."""
import json
import pathlib
import re

from backends.base import Backend, HOST, PORT, Launch, digest, file_digest, terminate_tree, write_runtime


class Frontend(Backend):
    """The owned listener is the frontend interpreter; its runtime config is fingerprinted."""
    RESERVED_ARGS = frozenset({'-m', '--model', '--ctx', '--pack', '--max-context', '--serve', '--gpus',
                               '--model-url', '--rpc', '--parallel'})

    def record(self, profile, process, launch):
        return dict(exe=process.exe(), engine_exe=str(profile['exe']), command=process.cmdline(),
                    runtime_config=str(launch.runtime), runtime_sha256=file_digest(launch.runtime),
                    settings_sha256=digest(profile[self.NAME]))

    def matching_record(self, record, cmdline):
        return cmdline == record.get('command') and file_digest(record['runtime_config']) == record.get('runtime_sha256')


class DeepSeekFrontend(Frontend):
    """One-slot DeepSeek frontends (``serve/server.py`` style) with a JSON runtime config."""
    AUTH_ENV = 'STRATA_API_KEY'
    ENV_PREFIXES = ('STRATA_',)
    FORBIDDEN_ENV = ('STRATA_API_KEY', 'MAYA_API_KEY')
    PATHS = ('server_python', 'server_script', 'tokenizer', 'pack')
    SCRIPT = ('serve', 'server.py')
    FRONTEND_ENGINE = 'strata'
    SCRIPT_DEPTH = 1   # cwd = server_script.parents[SCRIPT_DEPTH]
    STRUCTURED_OUTPUT = 'validated'
    STRICT_TOOL_SCHEMA = False
    RESPONSES = True
    DEFAULT_OUTPUT_TOKENS = 32768

    def validate(self, entry):
        name = self.label_text
        if entry.get('slots', 1) != 1:
            raise ValueError(f'{name} supports one serving slot')
        for field in self.PATHS:
            if not pathlib.Path(entry.get(field, '')).is_absolute():
                raise ValueError(f'{name} requires absolute {field}')
        if pathlib.Path(entry['server_script']).parts[-len(self.SCRIPT):] != self.SCRIPT:
            raise ValueError(f'{name} requires its {"/".join(self.SCRIPT)} adapter')
        env = entry.get('env', {})
        if not isinstance(env, dict) or any(
                not isinstance(k, str) or not isinstance(v, str) or k in self.FORBIDDEN_ENV
                or not (k.startswith(self.ENV_PREFIXES) or k in ('PYTHONPATH', 'CUDA_DEVICE_ORDER', 'CUDA_VISIBLE_DEVICES'))
                for k, v in env.items()):
            raise ValueError(f'Invalid {name} launch environment')
        args = entry.get('args', [])
        if not isinstance(args, list) or any(not isinstance(a, str) or a.partition('=')[0] in self.RESERVED_ARGS for a in args):
            raise ValueError(f'{name} args must not override model, context or transport')

    def label(self, entry, context, slots):
        return shared_pool_label(entry, context, slots)

    def settings(self, entry):
        result = {field: entry[field] for field in self.PATHS}
        result['env'] = dict(entry.get('env', {}))
        return result

    def verify_assets(self, profile):
        name, settings = self.label_text, profile[self.NAME]
        for field in ('server_python', 'server_script'):
            if not pathlib.Path(settings[field]).is_file():
                raise ValueError(f'Missing {name} {field}')
        if not (pathlib.Path(settings['tokenizer']) / 'vocab.json').is_file():
            raise ValueError(f'Missing {name} tokenizer')
        model = pathlib.Path(profile['artifact'])
        split = re.fullmatch(r'(.*)-(\d{5})-of-(\d{5})\.gguf', model.name)
        if split:
            for number in range(1, int(split[3]) + 1):
                shard = model.with_name(f'{split[1]}-{number:05d}-of-{split[3]}.gguf')
                if not shard.is_file():
                    raise ValueError(f'Missing {name} model shard: {shard.name}')
        if 'pack' in settings:
            pack = pathlib.Path(settings['pack'])
            for file in ('ds4.txt', 'tensors.txt', 'engram.bin'):
                if not (pack / file).is_file():
                    raise ValueError(f'Missing {name} pack {file}')
            metadata = dict(line.split(' ', 1) for line in (pack / 'ds4.txt').read_text().splitlines() if ' ' in line)
            model_dir = pathlib.Path(metadata.get('model_dir', model.parent))
            for line in (pack / 'tensors.txt').read_text().splitlines():
                if line.startswith('file '):
                    target = model_dir / line.split(' ', 2)[2]
                    if not target.is_file():
                        raise ValueError(f'Missing {name} packed asset: {target.name}')

    def engine_args(self, profile):
        return ['--pack', profile[self.NAME]['pack'], '--max-context', str(profile['context']), *profile['args']]

    def runtime_extra(self):
        return {}

    def launch(self, profile, state_dir, secret):
        settings = profile[self.NAME]
        cfg = dict(exe=str(profile['exe']), args=self.engine_args(profile),
                   cwd=str(pathlib.Path(settings['server_script']).parents[self.SCRIPT_DEPTH]),
                   tokenizer=settings['tokenizer'], model_name=profile['model'], parallel=1,
                   host=HOST, port=PORT, engine_ready_s=600, **self.runtime_extra(), open_browser=False, api_monitor=False)
        path = write_runtime(state_dir, self.NAME, lambda path: {**cfg, 'log': str(path.with_suffix('.engine.log'))})
        command = [settings['server_python'], settings['server_script'], '--engine', self.FRONTEND_ENGINE,
                   '--config', str(path), '--host', HOST, '--port', str(PORT)]
        env = dict(settings.get('env', {}))
        if secret:
            env[self.AUTH_ENV] = secret
        return Launch(command, env, path)

    def matching_profile(self, record, profile, cmdline):
        if not self.matching_record(record, cmdline):
            return False
        settings = profile[self.NAME]
        cfg = json.loads(pathlib.Path(record['runtime_config']).read_text())
        return (pathlib.Path(cmdline[0]).resolve() == pathlib.Path(settings['server_python']).resolve()
                and pathlib.Path(cmdline[1]).resolve() == pathlib.Path(settings['server_script']).resolve()
                and pathlib.Path(cfg['exe']).resolve() == pathlib.Path(profile['exe']).resolve()
                and cfg['args'] == self.engine_args(profile)
                and cfg['model_name'] == profile['model'] and cfg['tokenizer'] == settings['tokenizer']
                and record.get('settings_sha256') == digest(settings))

    def ready(self, profile, fetch):
        status = fetch('/v1/status')
        return (status.get('loaded') is True and status.get('model') == profile['model']
                and status.get('context', {}).get('native') == profile['context']
                and status.get('concurrency', {}).get('serving') == 1
                and fetch('/health').get('status') == 'ok')

    def vision(self, args):
        index = args.index('--vision') if '--vision' in args else -1
        return index >= 0 and index + 1 < len(args) and args[index + 1] == 'on'

    def metadata(self, key, profile, store, ceiling):
        return dict(kv_cache_tokens=profile['context'], supports_vision=self.vision(profile.get('args') or []),
                    default_max_output_tokens=min(self.DEFAULT_OUTPUT_TOKENS, ceiling) if self.DEFAULT_OUTPUT_TOKENS else None)

    def stop(self, process, record):
        terminate_tree(process)


def shared_pool_label(entry, context, slots):
    """Label for engines whose slots share one context pool: show the request limit."""
    from ai_profiles import profile_name
    if slots > 1:
        window = f"{context // 1024}K" if context % 1024 == 0 else f"{context:,}"
        return f'{entry["label"]} · {slots} slots · {window} request limit'
    return profile_name(entry['label'], context, slots)
