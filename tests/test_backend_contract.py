"""Every bundled backend meets the contract; a template copy works as a user plugin."""
import valet_test_env  # isolates config and state; keep first
import pathlib
import shutil
import tempfile
import unittest
from unittest.mock import patch

import ai_config
import ai_ninfer
import backends
from ai_capabilities import capabilities
from ai_provider_runtime import catalog
from backends.base import Backend, check, launch_fingerprint

ROOT = pathlib.Path(__file__).resolve().parents[1]
BUNDLED = {'basalt', 'delta', 'dsv41', 'infernix', 'llamacpp', 'maya', 'ninfer', 'strata'}
HOOKS = ('validate', 'settings', 'label', 'verify_assets', 'command', 'credentials', 'launch', 'record',
         'matching_record', 'matching_profile', 'ready', 'serving', 'stop', 'telemetry', 'metadata',
         'serving_python', 'prepare_request')


class BundledBackendTests(unittest.TestCase):
    def test_every_bundled_backend_satisfies_the_contract(self):
        loaded = backends.load(reload=True)
        self.assertEqual(backends.ISSUES, [])
        self.assertEqual(set(loaded), BUNDLED)
        for name, backend in loaded.items():
            with self.subTest(backend=name):
                self.assertEqual(check(backend), [])
                self.assertEqual(backend.NAME, name)
                self.assertTrue(backend.label_text)
                self.assertIsInstance(backend.RESERVED_ARGS, frozenset)
                self.assertIn(backend.TOOL_CALLING, (True, None))
                for hook in HOOKS:
                    self.assertTrue(callable(getattr(backend, hook)), hook)
                if not backend.EXTERNAL:
                    self.assertTrue(backend.EXECUTABLE.endswith('.exe'))
                    overrides = type(backend).command is not Backend.command or type(backend).launch is not Backend.launch
                    self.assertTrue(overrides)
                self.assertEqual(backends.for_record({'backend': name}), backend)

    def test_records_from_older_versions_resolve_by_executable(self):
        self.assertEqual(backends.for_record({'exe': 'C:/x/llama-server.exe'}).NAME, 'llamacpp')
        self.assertEqual(backends.for_record({'exe': 'C:/x/infernix-serve.exe'}).NAME, 'infernix')
        self.assertIsNone(backends.for_record({'exe': 'C:/x/other.exe'}))

    def test_contract_check_reports_missing_required_hooks(self):
        class Empty(Backend):
            NAME = 'empty'
        self.assertIn('implement command() or launch()', check(Empty()))
        self.assertTrue(check(object()))


class PluginTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = pathlib.Path(directory.name)
        self.plugins = self.root / 'plugins'
        self.plugins.mkdir()
        self.addCleanup(backends.load, reload=True)
        self.exe = self.root / 'example-server.exe'
        self.artifact = self.root / 'model.gguf'
        for path in (self.exe, self.artifact):
            path.write_bytes(b'fixture')
        self.entry = dict(engine='example', label='Example', exe=str(self.exe), artifact=str(self.artifact),
                          model='example-model', context=32768, slots=2, auth=True, args=['--threads', '8'])

    def load(self, **config):
        return backends.load(dict(backend_dirs=[str(self.plugins)], **config), reload=True)

    def test_template_copy_is_discovered_and_runs_end_to_end_without_core_changes(self):
        shutil.copy(ROOT / 'backends/_template.py', self.plugins / 'example.py')
        self.assertIn('example', self.load())
        self.assertEqual(backends.ISSUES, [])
        config = {'profiles': {'ex': self.entry}, 'api_key': 'plugin-secret'}
        with patch.object(ai_ninfer, 'CONFIG', config):
            profile = ai_ninfer.descriptors(pathlib.Path('python.exe'))['ex']
        ai_ninfer.verify_assets(profile)
        self.assertEqual(profile['label'], 'Example · 2 agents · 32K each')
        backend = backends.get('example')
        launch = backend.launch(profile, self.root, 'plugin-secret')
        self.addCleanup(lambda: [pathlib.Path(p).unlink(missing_ok=True) for p in launch.files])
        self.assertEqual(launch.command[:3], [str(self.exe), '--model', str(self.artifact)])
        self.assertNotIn('plugin-secret', ' '.join(launch.command))
        self.assertEqual(pathlib.Path(launch.command[-1]).read_text(), 'plugin-secret')
        # Default ownership: the exact recorded command and the profile's launch fingerprint.
        record = dict(command=launch.command, profile_sha256=launch_fingerprint(profile))
        self.assertTrue(backend.matching_record(record, launch.command))
        self.assertTrue(backend.matching_profile(record, profile, launch.command))
        self.assertFalse(backend.matching_profile(record, {**profile, 'context': 16384}, launch.command))
        self.assertFalse(backend.matching_record(record, launch.command + ['--other']))
        self.assertTrue(backend.ready(profile, lambda path: {'status': 'ok'}))
        info = catalog({'ex': profile}, None)['ex']
        self.assertEqual((info['kv_cache_tokens'], info['kv_cache_tokens_per_slot'], info['kv_shared']), (65536, 32768, False))
        self.assertEqual(capabilities(profile)['structured_output']['formats'], [])

    def test_reserved_listener_flags_and_wrong_executable_are_rejected(self):
        shutil.copy(ROOT / 'backends/_template.py', self.plugins / 'example.py')
        self.load()
        for change in ({'args': ['--port', '1']}, {'args': ['--ctx-size=1']}, {'exe': str(self.root / 'other.exe')},
                       {'artifact': str(self.root / 'model.bin')}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                ai_ninfer.describe('ex', {**self.entry, **change}, 'python.exe')

    def test_unknown_engine_and_broken_plugins_are_reported_not_fatal(self):
        (self.plugins / 'broken.py').write_text('raise RuntimeError("fixture failure")\n')
        (self.plugins / 'basalt.py').write_text((ROOT / 'backends/_template.py').read_text(encoding='utf-8')
                                                 .replace("NAME = 'example'", "NAME = 'basalt'"), encoding='utf-8')
        loaded = self.load()
        self.assertEqual(set(loaded), BUNDLED)
        self.assertTrue(any('broken' in issue and 'fixture failure' in issue for issue in backends.ISSUES))
        self.assertTrue(any("'basalt' is already provided" in issue for issue in backends.ISSUES))
        issues = []
        config = {'profiles': {'ex': self.entry, 'bad': 'not an object'}}
        with patch.object(ai_ninfer, 'CONFIG', config):
            self.assertEqual(ai_ninfer.descriptors('python.exe', issues), {})
            with self.assertRaisesRegex(ValueError, "Unknown engine 'example'"):
                ai_ninfer.descriptors('python.exe')
        self.assertTrue(any(issue.startswith('ex: Unknown engine') for issue in issues))
        self.assertEqual(len(issues), 2)

    def test_plugin_calling_sys_exit_is_reported_not_fatal(self):
        (self.plugins / 'quits.py').write_text('import sys\nsys.exit("fixture exit")\n')
        loaded = self.load()
        self.assertEqual(set(loaded), BUNDLED)
        self.assertTrue(any('quits' in issue and 'SystemExit' in issue for issue in backends.ISSUES))

    def test_package_plugin_imports_its_own_submodules(self):
        package = self.plugins / 'example'
        package.mkdir()
        template = (ROOT / 'backends/_template.py').read_text(encoding='utf-8')
        (package / 'helper.py').write_text('LABEL = "Packaged example"\n')
        (package / '__init__.py').write_text(template.replace("    LABEL = 'Example'", "    LABEL = helper.LABEL")
                                             .replace('from backends.base import', 'from . import helper\nfrom backends.base import'),
                                             encoding='utf-8')
        loaded = self.load()
        self.assertEqual(backends.ISSUES, [])
        self.assertEqual(loaded['example'].LABEL, 'Packaged example')

    def test_missing_plugin_folder_is_an_issue(self):
        backends.load(dict(backend_dirs=[str(self.root / 'absent')]), reload=True)
        self.assertEqual(backends.ISSUES, ['backend_dirs entry not found: absent'])


class ConfigKeyTests(unittest.TestCase):
    def test_profiles_key_wins_over_legacy_ninfer_profiles(self):
        self.assertEqual(ai_config.profile_entries({'ninfer_profiles': {'a': {}}}), {'a': {}})
        self.assertEqual(ai_config.profile_entries({'ninfer_profiles': {'a': {}}, 'profiles': {'b': {}}}), {'b': {}})
        self.assertEqual(ai_config.profile_entries({}), {})

    def test_both_profile_keys_are_reported(self):
        issues = []
        with patch.object(ai_ninfer, 'CONFIG', {'profiles': {}, 'ninfer_profiles': {'old': {}}}):
            self.assertEqual(ai_ninfer.descriptors('python.exe', issues), {})
        self.assertEqual(issues, ['config: both profiles and ninfer_profiles are set; ninfer_profiles is ignored'])

    def test_unknown_engine_is_not_given_default_behaviour(self):
        with self.assertRaisesRegex(ValueError, "Unknown engine 'custom'"):
            backends.resolve('custom')

    def test_api_key_falls_back_to_legacy_key_and_environment(self):
        with patch.dict(ai_config.os.environ, {'STRATA_API_KEY': 'env'}):
            self.assertEqual(ai_config.api_key({'api_key': ' new ', 'strata_api_key': 'old'}), 'new')
            self.assertEqual(ai_config.api_key({'strata_api_key': 'old'}), 'old')
            self.assertEqual(ai_config.api_key({}), 'env')

    def test_comfyui_url_prefers_activity_over_on_demand(self):
        self.assertEqual(ai_config.comfyui_url({'on_demand': {'comfyui_url': 'a'}, 'activity': {'comfyui_url': 'b'}}), 'b')
        self.assertEqual(ai_config.comfyui_url({'on_demand': {'comfyui_url': 'a'}}), 'a')
        self.assertEqual(ai_config.comfyui_url({}), '')


if __name__ == '__main__':
    unittest.main()
