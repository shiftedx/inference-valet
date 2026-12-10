"""Imported first by every test module: tests never read or write a real installation.

Without AI_PROFILES_CONFIG, a throwaway config gives Valet a temporary backend root and
state directory. Any configuration that resolves to the default AIProfiles state folder
is refused, so issue records, stop stamps and settings stay out of live state.
"""
import atexit
import json
import os
import pathlib
import shutil
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

if not os.environ.get('AI_PROFILES_CONFIG'):
    _directory = pathlib.Path(tempfile.mkdtemp(prefix='valet-tests-'))
    atexit.register(shutil.rmtree, _directory, True)
    (_directory / 'config.json').write_text(json.dumps(dict(
        strata_root=str(_directory / 'strata'), state_dir=str(_directory / 'state'),
        on_demand=dict(enabled=True))), encoding='utf-8')
    os.environ['AI_PROFILES_CONFIG'] = str(_directory / 'config.json')

import ai_config  # noqa: E402  (resolved after the environment is fixed)

_default = pathlib.Path(os.environ.get('LOCALAPPDATA', str(pathlib.Path.home() / 'AppData/Local'))) / 'AIProfiles'
# Files only a real Valet installation leaves in its state folder.
RUNTIME_FILES = ('control.lock', 'idle-settings.json', 'ninfer-owner.json', 'last-issue.json', 'profile-names.json')
_temp = pathlib.Path(tempfile.gettempdir()).resolve()
_live = _temp not in ai_config.STATE_DIR.parents and any((ai_config.STATE_DIR / name).exists() for name in RUNTIME_FILES)
if (ai_config.STATE_DIR == _default.resolve() or ai_config.CONFIG_PATH == (ROOT / 'config.json').resolve() or _live):
    raise RuntimeError('Tests need an isolated AI_PROFILES_CONFIG whose state_dir is not a live Valet state folder.')
