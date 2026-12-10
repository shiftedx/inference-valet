"""Strata: an external deployment that owns its profiles, launcher and lazy listener.

Valet discovers ``<strata_root>/profiles/*.json`` (``ai_profiles.ProfileStore``), starts
the installed ``launch_strata_profile.py`` wrapper (the other files in this folder),
warms the listener with ``POST /load`` and identifies it through ``/v1/status`` plus
the deployment's ``profile-logs/active-profile.json``. That integration lives in
``ai-launcher.py``, ``ai_profiles.py``, ``ai_profile_editor.py``, ``ai_demand.py``,
``ai_next_load.py`` and ``ai_runtime_details.py``; this module holds what the
generic contract covers.
"""
import pathlib

from backends.base import Backend


class Strata(Backend):
    NAME = 'strata'
    LABEL = 'Strata'
    EXTERNAL = True
    ON_DEMAND = True
    CONTEXT_RESERVE = 8
    RESPONSES = True
    STRUCTURED_OUTPUT = 'validated'
    TOOL_CALLING = True
    STRICT_TOOL_SCHEMA = False

    def serving(self, profile, fetch):
        status = fetch('/v1/status')
        return (status.get('loaded') is True and status.get('model') == profile['model']
                and status.get('context', {}).get('native') == profile['context']
                and status.get('concurrency', {}).get('serving') == profile['slots'])

    def identify(self, profiles, listener, fetch, root):
        """Profile key served by a verified external listener, or None."""
        from ai_profiles import read_object
        status = fetch('/v1/status')
        matches = {key: profile for key, profile in profiles.items() if
                   profile['engine'] == self.NAME and profile['model'] == status['model'] and
                   profile['context'] == status['context']['native'] and
                   profile['slots'] == status['concurrency']['serving']}
        try:
            state = read_object(pathlib.Path(root) / 'profile-logs/active-profile.json')
            if listener.pid == state['server_pid'] and abs(listener.create_time() - state['server_started']) < .01:
                return next((key for key, profile in matches.items() if profile['profile'] == state['profile']), None)
        except (OSError, ValueError, KeyError, TypeError):
            pass
        # A separate Strata launcher may have overwritten the snapshot. The listener
        # and its live model, context and slots still identify an unambiguous profile.
        return next(iter(matches)) if len(matches) == 1 else None

    def metadata(self, key, profile, store, ceiling):
        from ai_profiles import read_object
        result, path, shared = {}, None, None
        try:
            path, shared, _ = store.paths(key)
            source = read_object(path)
            vision = source.get('vision')
            args = source.get('args', [])
            if '--vision' in args:
                exe = pathlib.PureWindowsPath(str(source.get('exe', ''))).name.lower()
                if exe.startswith('strata-inkling') or source.get('arch') == 'inkling2_loop':
                    index = args.index('--vision') + 1
                    if index < len(args):
                        cwd = pathlib.Path(source.get('cwd') or path.parent)
                        result['supports_vision'] = (cwd / pathlib.Path(args[index])).is_file()
                else:
                    result['supports_vision'] = isinstance(vision, dict) and all(
                        vision.get(field) for field in ('exe', 'mmproj', 'model'))
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            pass
        try:
            limit = read_object(shared, {}).get('max_tokens', read_object(path).get('max_tokens'))
            if type(limit) is int and limit > 0:
                result['default_max_output_tokens'] = min(limit, ceiling)
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            pass
        return result

    def serving_python(self, profile):
        command = profile.get('command') or []
        return (command[0] if command else ''), ''


backend = Strata()
