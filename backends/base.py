"""The backend contract: one class per inference engine, with safe defaults.

A backend is a module in ``backends/`` (or a ``backend_dirs`` folder) that exposes
``backend = MyEngine()``, where ``MyEngine`` subclasses :class:`Backend`. Profiles
select it by name: ``{"engine": "<NAME>", ...}`` under ``profiles`` in config.json.
Copy ``backends/_template.py`` to start; ``backends/basalt.py`` is the reference.

Required
    NAME                      profile ``engine`` value; unique
    command(profile)          argv that serves ``profile`` on HOST:PORT
                              (or override launch() instead)

Optional (defaults in brackets)
    LABEL                     display name [NAME]
    EXECUTABLE                expected ``exe`` file name [any]
    ARTIFACT_SUFFIXES         accepted model file suffixes [any]
    RESERVED_ARGS             extra ``args`` flags a profile may not override [none];
                              Valet always reserves --host --port --max-context
                              --max-concurrency --model-id --config (checked once
                              by check_args(), before validate())
    AUTH                      'required' | 'optional' | 'unsupported' ['optional']
    CONTEXT_RESERVE           tokens the engine keeps out of the context [0]
    RESPONSES                 forwards POST /v1/responses [False]
    STRUCTURED_OUTPUT         'grammar' | 'validated' | None [None]
    TOOL_CALLING, STRICT_TOOL_SCHEMA, ANTHROPIC_OUTPUT_FORMAT   [None = unknown]
    validate(entry)           raise ValueError for a bad config entry [args check]
    settings(entry)           engine fields kept as profile[NAME] [{}]
    label(entry, context, slots)          picker label
    verify_assets(profile)    raise ValueError before switching models [no-op]
    credentials(profile, secret, state_dir) -> Launch   pass the Valet API token
                              without putting it in argv [refuse]
    launch(profile, state_dir, secret) -> Launch        [command() + credentials()]
    record(profile, process, launch)       extra ownership-record fields [{}]. Valet
                                           already records the started process's real
                                           ``exe`` (e.g. python.exe when command[0] is an
                                           interpreter or launcher), ``engine_exe``
                                           (the profile's exe), pid, creation time and
                                           command line; ownership compares those.
    matching_record(record, cmdline)       live process still matches its record
                                           [exact recorded command line]
    matching_profile(record, profile, cmdline)   running launch serves ``profile``
                                           [record and profile fingerprint match]
    ready(profile, fetch)     startup readiness after /v1/models lists the model [True]
    serving(profile, fetch)   resident-model check for discovery [ready()]
    stop(process, record)     graceful-first stop of a verified owned process
                              [terminate the process tree]. Only send a graceful
                              request when owns_listener(process); re-check
                              matching_record() before terminating.
    telemetry(fetch, sample) -> (metrics, status)   [/metrics and /v1/status]
    metadata(key, profile, store, ceiling)   model-discovery overrides [independent slots]
    serving_python(profile)   (python, PYTHONPATH) for schema-validator probes
    prepare_request(profile, path, payload)   adjust a request body in place [no-op]
    performance_observer      callable(started) -> request observer, or None
    EXTERNAL                  Strata only: an external deployment owns the profiles,
                              processes and a lazy listener that warms on request.
                              Core modules keep Strata-specific paths for it
                              (ai_profiles, ai-launcher, ai_next_load, ai_demand).

Valet itself keeps: listener ownership verification, game/resource admission,
the memory guard, recovery limits, provider auth and request queueing.
``fetch(path)`` returns parsed JSON from the authenticated local listener.
"""
from dataclasses import dataclass, field
import hashlib
import json
import math
import pathlib
import tempfile

import psutil

HOST = '127.0.0.1'
PORT = 8080
# Valet always owns the listener, context and slot settings of every engine.
CORE_RESERVED_ARGS = frozenset({'--host', '--port', '--max-context', '--max-concurrency', '--model-id', '--config'})


@dataclass
class Launch:
    command: list
    env: dict = field(default_factory=dict)
    runtime: pathlib.Path | None = None   # runtime config; fingerprinted for ownership
    files: list = field(default_factory=list)   # deleted when the server exits


def number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def ratio(n, d, scale=1):
    return n / d * scale if number(n) is not None and number(d) is not None and d > 0 else None


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def file_digest(path):
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


def flag_value(args, index):
    """Value of args[index] as --flag=value or --flag value."""
    flag, equals, value = args[index].partition('=')
    return value if equals else args[index + 1] if index + 1 < len(args) else ''


def int_option(args, flag):
    """A single explicit positive integer override, including --flag=value."""
    values = [flag_value(args, i) for i, arg in enumerate(args) if arg.partition('=')[0] == flag]
    try:
        value = int(values[0]) if len(values) == 1 else None
    except (TypeError, ValueError):
        return None
    return value if value and value > 0 else None


def write_secret(state_dir, text, suffix='.txt'):
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', suffix=suffix,
                                     prefix='backend-auth-', dir=state_dir, delete=False) as stream:
        stream.write(text)
    return pathlib.Path(stream.name)


def write_runtime(state_dir, prefix, config):
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', suffix='.json',
                                     prefix=prefix + '-run-', dir=state_dir, delete=False) as stream:
        path = pathlib.Path(stream.name)
        json.dump(config(path) if callable(config) else config, stream, indent=2)
    return path


def local_request(path, body=None, timeout=3):
    """JSON from the managed listener with the Valet token; POST when ``body`` is given."""
    import urllib.request
    from ai_config import api_key
    key = api_key()
    headers = {'Authorization': 'Bearer ' + key} if key else {}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers['Content-Type'] = 'application/json'
    request = urllib.request.Request(f'http://{HOST}:{PORT}{path}', data=data, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


def owns_listener(process, port=PORT):
    """True when ``process`` itself holds Valet's loopback listener (never another app on the port)."""
    try:
        return any(c.status == psutil.CONN_LISTEN and c.laddr.port == port and c.laddr.ip in (HOST, '0.0.0.0')
                   for c in process.net_connections(kind='tcp'))
    except (OSError, psutil.Error):
        return False


def terminate_tree(process):
    try:
        for child in reversed(process.children(recursive=True)):
            try:
                child.terminate()
            except psutil.Error:
                pass
        process.terminate()
    except psutil.NoSuchProcess:
        pass


def launch_fingerprint(profile):
    """What a running launch must still match: the profile's launch-relevant fields."""
    return digest({key: str(profile[key]) if isinstance(profile.get(key), pathlib.Path) else profile.get(key)
                   for key in ('engine', 'exe', 'artifact', 'model', 'context', 'slots', 'args', profile['engine'])})


class Backend:
    NAME = ''
    LABEL = ''
    EXECUTABLE = None
    ARTIFACT_SUFFIXES = ()
    RESERVED_ARGS = frozenset()
    AUTH = 'optional'
    CONTEXT_RESERVE = 0
    RESPONSES = False
    STRUCTURED_OUTPUT = None
    TOOL_CALLING = None
    STRICT_TOOL_SCHEMA = None
    ANTHROPIC_OUTPUT_FORMAT = None
    # Strata only: an external deployment owns profiles and processes, and its listener
    # may stay up unloaded, warm on request and be recovered (see backends/strata).
    EXTERNAL = False
    performance_observer = None

    @property
    def label_text(self):
        return self.LABEL or self.NAME

    # Profile
    def check_args(self, entry):
        """The one reserved-flag check (Valet's and RESERVED_ARGS); not meant to be overridden."""
        args = entry.get('args', [])
        reserved = CORE_RESERVED_ARGS | self.RESERVED_ARGS
        if not isinstance(args, list) or any(not isinstance(a, str) or a.partition('=')[0] in reserved for a in args):
            raise ValueError(f'{self.label_text} args must not override the model, listener, context, slots or authentication')

    def validate(self, entry):
        if self.AUTH == 'required' and entry.get('auth') is not True:
            raise ValueError(f'{self.label_text} requires auth: true and a Valet API token')
        if self.AUTH == 'unsupported' and entry.get('auth'):
            raise ValueError(f'{self.label_text} does not accept Valet API token forwarding')

    def settings(self, entry):
        return {}

    def label(self, entry, context, slots):
        from ai_profiles import profile_name
        return profile_name(entry['label'], context, slots)

    def verify_assets(self, profile):
        pass

    # Launch
    def command(self, profile):
        raise NotImplementedError(f'{self.label_text} must implement command() or launch()')

    def credentials(self, profile, secret, state_dir):
        raise ValueError(f'{self.label_text} does not accept Valet API token forwarding')

    def launch(self, profile, state_dir, secret):
        result = Launch(list(self.command(profile)))
        if secret:
            extra = self.credentials(profile, secret, state_dir)
            result.command += extra.command
            result.env.update(extra.env)
            result.files += extra.files
        return result

    # Ownership
    def record(self, profile, process, launch):
        return {}

    def matching_record(self, record, cmdline):
        return bool(record.get('command')) and cmdline == record['command']

    def matching_profile(self, record, profile, cmdline):
        return self.matching_record(record, cmdline) and record.get('profile_sha256') == launch_fingerprint(profile)

    # Readiness
    def ready(self, profile, fetch):
        return True

    def serving(self, profile, fetch):
        return self.ready(profile, fetch)

    def stop(self, process, record):
        terminate_tree(process)

    # Telemetry and provider
    def telemetry(self, fetch, sample):
        return fetch('/metrics'), fetch('/v1/status')

    def metadata(self, key, profile, store, ceiling):
        return {}

    def serving_python(self, profile):
        settings = profile.get(self.NAME) or {}
        return settings.get('server_python', ''), (settings.get('env') or {}).get('PYTHONPATH', '')

    def prepare_request(self, profile, path, payload):
        pass


def check(backend):
    """Contract errors for a loaded backend; an empty list means usable."""
    errors = []
    if not isinstance(backend, Backend):
        return ['backend must be an instance of backends.base.Backend']
    if not isinstance(backend.NAME, str) or not backend.NAME or not backend.NAME.replace('_', '').replace('-', '').isalnum():
        errors.append('NAME must be a short alphanumeric engine name')
    if not backend.EXTERNAL and type(backend).command is Backend.command and type(backend).launch is Backend.launch:
        errors.append('implement command() or launch()')
    if backend.AUTH not in ('required', 'optional', 'unsupported'):
        errors.append('AUTH must be required, optional or unsupported')
    if backend.STRUCTURED_OUTPUT not in (None, 'grammar', 'validated'):
        errors.append('STRUCTURED_OUTPUT must be None, grammar or validated')
    return errors
