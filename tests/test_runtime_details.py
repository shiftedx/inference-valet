import valet_test_env  # isolates config and state; keep first
import json
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from ai_runtime_details import RuntimeDetailsReader


class RuntimeDetailsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = pathlib.Path(self.temporary.name)
        self.logs = self.root / 'profile-logs'
        self.logs.mkdir()
        self.process = Mock(pid=42)
        self.process.create_time.return_value = 100
        self.process.is_running.return_value = True
        self.log = self.logs / 'engine.log'
        self.log.write_text('startup facts')
        self.config = self.logs / 'run.json'
        self.config.write_text(json.dumps({'log': str(self.log), 'args': ['--kv', 'int8']}))
        self.active = self.logs / 'active-profile.json'
        self.active.write_text(json.dumps({'server_pid': 42, 'server_started': 100, 'config': str(self.config)}))
        self.reader = RuntimeDetailsReader(self.root)

    def read(self):
        return self.reader.read([(self.process, 'strata-server')], self.process)






    def test_pending_engine_settings_compare_saved_and_active_values(self):
        record = json.loads(self.active.read_text())
        record['profile'] = 'quality-iq3-xxs'
        self.active.write_text(json.dumps(record))
        profiles = self.root / 'profiles'
        profiles.mkdir()
        saved = profiles / 'quality-iq3-xxs.json'
        saved.write_text(json.dumps({'args': ['--kv', 'int8']}))
        config, _ = self.read()
        self.assertFalse(self.reader.pending_memory(config))
        saved.write_text(json.dumps({'args': ['--kv', 'int8', '--ple-io', 'ram', '--prefill', 'auto']}))
        self.assertTrue(self.reader.pending_memory(config))
        self.assertEqual(config['args'], ['--kv', 'int8'])

