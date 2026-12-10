"""Backend registry: bundled engines in this package plus optional ``backend_dirs``.

The contract is documented in ``backends/base.py``; ``backends/_template.py`` is a
starting point. A module (``name.py``) or package (``name/__init__.py``) whose name
does not start with ``_`` is a backend when it defines ``backend``. Bundled names win
over plugins of the same name. Problems never stop Valet: they are listed in ISSUES.
"""
import importlib
import importlib.util
import pathlib
import sys

from backends.base import check

ROOT = pathlib.Path(__file__).resolve().parent
ISSUES = []
_LOADED = None


def _candidates(directory):
    for path in sorted(pathlib.Path(directory).iterdir(), key=lambda p: p.name.casefold()):
        if path.name.startswith(('_', '.')) or path.name == 'base.py':
            continue
        if path.suffix == '.py' and path.is_file():
            yield path.stem, path
        elif path.is_dir() and (path / '__init__.py').is_file():
            yield path.name, path / '__init__.py'


def _plugin_dirs(config):
    from ai_config import CONFIG_PATH
    dirs = config.get('backend_dirs') or []
    if not isinstance(dirs, list) or any(not isinstance(d, str) for d in dirs):
        ISSUES.append('backend_dirs must be a list of folder paths')
        return []
    result = []
    for value in dirs:
        path = pathlib.Path(value).expanduser()
        result.append(path if path.is_absolute() else CONFIG_PATH.parent / path)
    return result


def _add(found, name, load, origin):
    try:
        module = load()
        backend = getattr(module, 'backend', None)
        if backend is None:
            return
        errors = check(backend)
        if errors:
            raise ValueError('; '.join(errors))
        if backend.NAME in found:
            ISSUES.append(f'{origin}: engine {backend.NAME!r} is already provided; plugin ignored')
            return
        found[backend.NAME] = backend
    except KeyboardInterrupt:
        raise  # The user's Ctrl+C still stops Valet.
    except BaseException as exc:  # Even SystemExit: a broken plugin must not stop Valet or the others.
        ISSUES.append(f'{origin}: {type(exc).__name__}: {exc}')


def load(config=None, reload=False):
    """Name -> Backend for every usable bundled and plugin backend."""
    global _LOADED
    if _LOADED is not None and not reload:
        return _LOADED
    if config is None:
        from ai_config import CONFIG as config
    ISSUES.clear()
    found = {}
    for name, _ in _candidates(ROOT):
        _add(found, name, lambda name=name: importlib.import_module('backends.' + name), 'backends/' + name)
    for directory in _plugin_dirs(config):
        if not directory.is_dir():
            ISSUES.append(f'backend_dirs entry not found: {directory.name}')
            continue
        for name, path in _candidates(directory):
            def plugin(name=name, path=path):
                # Registered before running, so a package plugin can import its own submodules
                # (``from . import helper`` or ``valet_backend_<name>.helper``).
                module_name = 'valet_backend_' + name
                package = [str(path.parent)] if path.name == '__init__.py' else None
                spec = importlib.util.spec_from_file_location(module_name, path, submodule_search_locations=package)
                module = importlib.util.module_from_spec(spec)
                sys.modules[module_name] = module
                try:
                    spec.loader.exec_module(module)
                except BaseException:
                    sys.modules.pop(module_name, None)
                    raise
                return module
            _add(found, name, plugin, path.name if path.name != '__init__.py' else name)
    _LOADED = found
    return found


def get(name):
    return load().get(name)


def resolve(name):
    """The named backend; profiles with unknown engines were already skipped at discovery."""
    backend = get(name)
    if backend is None:
        raise ValueError(f'Unknown engine {name!r}')
    return backend


def for_record(record):
    """Backend of an ownership record; records from older versions name only the executable."""
    if record.get('backend'):
        return get(record['backend'])
    exe = pathlib.Path(record.get('exe', '')).name.lower()
    return next((b for b in load().values() if b.EXECUTABLE and b.EXECUTABLE.lower() == exe), None)
