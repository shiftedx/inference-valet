"""Template backend: copy to ``backends/<name>.py`` or a ``backend_dirs`` folder, then edit.

Hooks and defaults are listed in ``backends/base.py``; ``backends/basalt.py`` is the
complete reference. Valet supplies process ownership, the admission and memory guards,
game priority, recovery limits and the authenticated provider; a backend only says
how to start, recognize and read its engine. Register a profile in config.json::

    "profiles": {
      "my-model": {"engine": "example", "label": "My model", "exe": "C:/Engines/Example/example-server.exe",
                   "artifact": "C:/Models/my-model.gguf", "model": "my-model", "context": 32768,
                   "slots": 1, "auth": true}
    }

Run ``ai-launcher.py --list`` to check discovery; problems appear under ``backend_issues``
in ``ai-launcher.py --diagnose``.
"""
from backends.base import HOST, PORT, Backend, Launch, write_secret


class Example(Backend):
    NAME = 'example'                       # required: the profile's "engine"
    LABEL = 'Example'
    EXECUTABLE = 'example-server.exe'      # optional: reject a different executable
    ARTIFACT_SUFFIXES = ('.gguf',)         # optional: accepted model files
    RESERVED_ARGS = frozenset({'--ctx-size', '--parallel', '--api-key'})   # flags Valet controls
    RESPONSES = False                      # set True if POST /v1/responses works natively

    # Ownership: Valet records the started process's real exe and exact command line. If
    # command[0] is an interpreter or launcher (python.exe ...), that process is the one
    # recorded and stopped, so it must be the process that holds the listener.
    def command(self, profile):            # required: serve the profile on HOST:PORT
        return [str(profile['exe']), '--model', str(profile['artifact']),
                '--host', HOST, '--port', str(PORT),
                '--ctx-size', str(profile['context']), '--parallel', str(profile['slots']),
                *profile['args']]

    def credentials(self, profile, secret, state_dir):   # optional: profiles with "auth": true
        path = write_secret(state_dir, secret)            # never put the token in argv
        return Launch(['--api-key-file', str(path)], files=[path])

    def ready(self, profile, fetch):       # optional: stricter readiness than /v1/models
        return fetch('/health').get('status') == 'ok'


backend = Example()
