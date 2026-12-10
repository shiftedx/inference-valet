"""A config shaped like the live installation (fake paths) behaves exactly as before backends/."""
import valet_test_env  # isolates config and state; keep first
import json
import pathlib
import tempfile
import unittest
from unittest.mock import Mock, patch

import ai_ninfer
import backends
from ai_config import api_key, profile_entries
from ai_provider_runtime import catalog, loaded_profile
from backends.base import file_digest, digest
from backends.basalt import config as basalt_config

ROOT = pathlib.Path(__file__).resolve().parents[1]
FIXTURES = pathlib.Path(__file__).resolve().parent / 'fixtures'
CONFIG = json.loads((FIXTURES / 'live_shape_config.json').read_text(encoding='utf-8'))
# Captured from the pre-plugin code; the only intended change is the launcher script's path.
GOLDEN = json.loads((FIXTURES / 'basalt_golden.json').read_text(encoding='utf-8'))
LEGACY_LAUNCHER = '<ROOT>\\ai_basalt.py'


def normalize(value, runtime=None):
    text = json.dumps(value, default=str)
    if runtime:
        text = text.replace(json.dumps(str(runtime))[1:-1], '<RUNTIME>')
    text = text.replace(json.dumps(str(ROOT))[1:-1], '<ROOT>')
    return json.loads(text.replace('<ROOT>\\\\backends\\\\_basalt_launcher.py', LEGACY_LAUNCHER.replace('\\', '\\\\')))


class LiveConfigCompatibilityTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(ai_ninfer, 'CONFIG', CONFIG)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.profiles = ai_ninfer.descriptors(pathlib.Path('C:/Valet/.venv/Scripts/python.exe'))
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = pathlib.Path(directory.name)

    def test_legacy_keys_are_read_unchanged(self):
        self.assertEqual(set(profile_entries(CONFIG)), set(GOLDEN))
        self.assertEqual(api_key(CONFIG), 'fixture-token')

    def test_five_basalt_profiles_keep_descriptors_launch_and_metadata(self):
        self.assertEqual(set(self.profiles), set(GOLDEN))
        metadata = catalog(self.profiles, None)
        for key, profile in self.profiles.items():
            with self.subTest(profile=key):
                golden = GOLDEN[key]
                self.assertEqual(normalize(profile), golden['descriptor'])
                launch = backends.get('basalt').launch(profile, self.state, api_key(CONFIG))
                self.assertEqual(json.loads(launch.runtime.read_text()), golden['runtime_config'])
                self.assertEqual(normalize(launch.command, launch.runtime), golden['command'])
                # The token reaches Basalt's launcher through its environment, never argv.
                self.assertEqual(launch.env, {**golden['env'], 'STRATA_API_KEY': 'fixture-token'})
                self.assertNotIn('fixture-token', ' '.join(launch.command))
                self.assertEqual(normalize(metadata[key]), golden['catalog'])

    def test_server_started_by_the_previous_version_is_still_owned_and_loaded(self):
        key = 'basalt-agents'
        profile = self.profiles[key]
        runtime = self.state / 'basalt-run-old.json'
        runtime.write_text(json.dumps(basalt_config(profile)))
        command = [str(c) for c in GOLDEN[key]['command']]
        command = [c.replace('<ROOT>', str(ROOT)).replace('<RUNTIME>', str(runtime)) for c in command]
        # Exactly the record format the previous version wrote (no profile_sha256).
        record = dict(pid=4321, created=100.0, profile=key, exe='C:/Python/python.exe',
                      artifact=str(profile['artifact']), backend='basalt', engine_exe=str(profile['exe']),
                      command=command, runtime_config=str(runtime), runtime_sha256=file_digest(runtime),
                      settings_sha256=digest(profile['basalt']))
        owner = self.state / 'ninfer-owner.json'
        owner.write_text(json.dumps(record))
        process = Mock(pid=4321)
        process.create_time.return_value = 100.0
        process.exe.return_value = 'C:/Python/python.exe'
        process.cmdline.return_value = command
        process.is_running.return_value = True
        with patch.object(ai_ninfer, 'OWNER', owner), patch.object(ai_ninfer.psutil, 'Process', return_value=process):
            self.assertEqual(ai_ninfer.owned_process(), (process, record))
        status = dict(service='basalt', loaded=True, model=profile['model'], context={'native': profile['context']},
                      concurrency={'serving': profile['slots']})
        fetch = lambda path: {'/health': {'service': 'basalt', 'status': 'ok', 'api_key': True},
                              '/v1/status': status}[path]
        rows = lambda: [(process, 'ninfer-server')]
        listener = lambda processes: process if processes else None
        self.assertEqual(loaded_profile(self.profiles, rows, listener, lambda: (process, record), fetch, self.state), key)
        changed = dict(self.profiles, **{key: {**profile, 'context': 32768}})
        self.assertIsNone(loaded_profile(changed, rows, listener, lambda: (process, record), fetch, self.state))


if __name__ == '__main__':
    unittest.main()
