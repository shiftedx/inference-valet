import valet_test_env  # isolates config and state; keep first
import json
import pathlib
import tempfile
import unittest
from unittest.mock import Mock
from ai_provider import model_info
from ai_provider_runtime import catalog, loaded_profile, active_profile

class CatalogMetadataTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = pathlib.Path(self.directory.name)
        self.store = Mock()
        self.store.paths.side_effect = lambda key: (
            self.root / (key + '.json'), self.root / (key + '.shared.json'), self.root / 'names.json')
        self.strata = dict(label='Four agents', engine='strata', model='flash',
                           context=131072, slots=4, profile='four')
        self.native = dict(label='Shared', engine='infernix', model='dense',
                           context=131072, slots=6,
                           args=['--kv-capacity', '262144', '--default-max-tokens', '32768'])

    def test_native_pool_is_not_multiplied_by_concurrency(self):
        item = catalog({'n': self.native}, self.store)['n']
        info = model_info('n', item, loaded=True)
        self.assertEqual(info['kv_cache_tokens'], 262144)
        self.assertTrue(info['kv_shared'])
        self.assertIsNone(info['kv_cache_tokens_per_slot'])
        self.assertEqual(info['parallel_slots'], 6)
        self.assertEqual(info['context_length'], 131072)
        self.assertEqual(info['default_max_output_tokens'], 32768)
        self.assertEqual(info['max_output_tokens'], 131072)
        self.assertTrue(info['output_tokens_share_context'])
        self.assertTrue(info['loaded'])
        self.assertEqual(self.native['args'][1], '262144')

    def test_basalt_publishes_recommended_budgets_as_distinct_from_limits(self):
        profile = dict(label='Three agents', engine='basalt', model='inkling', context=163848, slots=3,
                       basalt={'model_settings': {'vision': 'dynamic'},
                               'token_budget': {'input_tokens': 131072, 'output_tokens': 32768}})
        info = model_info('inkling', catalog({'inkling': profile}, self.store)['inkling'])
        self.assertEqual(info['recommended_max_input_tokens'], 131072)
        self.assertEqual(info['recommended_max_output_tokens'], 32768)
        self.assertEqual(info['default_max_output_tokens'], 32768)
        self.assertEqual(info['max_output_tokens'], 163840)
        self.assertEqual(info['context_reserved_tokens'], 8)
        self.assertEqual(info['kv_cache_tokens'], 3 * 163848)
        self.assertEqual(info['kv_cache_tokens_per_slot'], 163848)
        self.assertFalse(info['kv_shared'])
        self.assertTrue(info['supports_vision'])
        self.assertTrue(info['supports_tool_calling'])
        self.assertTrue(info['supports_json_schema'])

    def test_basalt_budget_must_fit_the_native_reserve(self):
        from backends.basalt import backend
        validate = backend.validate
        entry = dict(server_python=str(self.root / 'python.exe'), artifact='inkling.basalt',
                     context=81928, slots=3, auth=True,
                     token_budget={'input_tokens': 65536, 'output_tokens': 16384})
        validate(entry)
        for budget in (dict(input_tokens=65537, output_tokens=16384), dict(input_tokens=True, output_tokens=16384),
                       dict(input_tokens=65536), [65536, 16384]):
            with self.subTest(budget=budget), self.assertRaises(ValueError):
                validate(dict(entry, token_budget=budget))

    def test_basalt_legacy_defaults_and_window_are_preserved(self):
        profile = dict(label='Inkling', engine='basalt', model='inkling', context=16384, slots=1,
                       basalt={'model_settings': {}})
        info = model_info('inkling', catalog({'inkling': profile}, self.store)['inkling'])
        self.assertEqual(info['default_max_output_tokens'], 16384 - 8)
        self.assertNotIn('recommended_max_input_tokens', info)

    def test_strata_independent_slots_and_output_defaults(self):
        path, shared, _ = self.store.paths('s')
        path.write_text(json.dumps({'max_tokens': 65536}))
        shared.write_text(json.dumps({'max_tokens': 32768}))
        item = catalog({'s': self.strata}, self.store)['s']
        self.assertFalse(item['kv_shared'])
        self.assertEqual(item['kv_cache_tokens'], 4 * 131072)
        self.assertEqual(item['kv_cache_tokens_per_slot'], 131072)
        self.assertEqual(item['default_max_output_tokens'], 32768)
        self.assertEqual(item['max_output_tokens'], 131072 - 8)
        self.assertEqual(item['context_reserved_tokens'], 8)
        shared.unlink()
        self.assertEqual(catalog({'s': self.strata}, self.store)['s']['default_max_output_tokens'], 65536)

    def test_unknown_auto_and_ambiguous_overrides_are_null(self):
        for args in ([], ['--kv-capacity', 'auto'],
                     ['--kv-capacity', '123', '--kv-capacity=456']):
            with self.subTest(args=args):
                item = catalog({'n': {**self.native, 'args': args}}, self.store)['n']
                self.assertIsNone(item['kv_cache_tokens'])
                self.assertIsNone(item['default_max_output_tokens'])
        item = catalog({'n': {**self.native, 'args': [
            '--kv-capacity=229376', '--default-max-tokens=8192']}}, self.store)['n']
        self.assertEqual(item['kv_cache_tokens'], 229376)
        self.assertEqual(item['default_max_output_tokens'], 8192)

    def test_bad_shared_settings_do_not_fabricate_an_output_default(self):
        path, shared, _ = self.store.paths('s')
        path.write_text('{}')
        shared.write_text('{broken')
        item = catalog({'s': self.strata}, self.store)['s']
        self.assertIsNone(item['default_max_output_tokens'])
        self.assertEqual(item['kv_cache_tokens'], 524288)

    def test_vision_follows_profile_configuration_without_loading(self):
        args = self.native['args'] + ['--vision', '--vision-offload', 'on']
        native = {**self.native, 'args': args}
        info = model_info('n', catalog({'n': native}, self.store)['n'])
        self.assertTrue(info['supports_vision'])
        self.assertEqual(info['input_modalities'], ['text', 'image'])
        self.assertFalse(info['loaded'])
        self.assertEqual(info['kv_cache_tokens'], 262144)
        text = model_info('n', catalog({'n': self.native}, self.store)['n'])
        self.assertFalse(text['supports_vision'])
        self.assertEqual(text['input_modalities'], ['text'])
        self.assertNotIn('--vision', self.native['args'])

    def test_strata_vision_requires_flag_and_complete_sidecar_settings(self):
        path, shared, _ = self.store.paths('s')
        vision = {'exe': 'vision.exe', 'mmproj': 'projection.gguf', 'model': 'model.gguf'}
        for source, expected in [({}, False), ({'args': ['--vision']}, False),
                                 ({'vision': vision}, False),
                                 ({'args': ['--vision'], 'vision': {**vision, 'mmproj': ''}}, False),
                                 ({'args': ['--vision'], 'vision': vision}, True)]:
            with self.subTest(source=source):
                path.write_text(json.dumps(source), encoding='utf-8')
                info = model_info('s', catalog({'s': self.strata}, self.store)['s'])
                self.assertEqual(info['supports_vision'], expected)
                self.assertEqual(info['input_modalities'], ['text', 'image'] if expected else ['text'])
        path.write_text('{broken', encoding='utf-8')
        self.assertFalse(catalog({'s': self.strata}, self.store)['s']['supports_vision'])


    def test_strata_inkling_vision_uses_native_shard(self):
        config, _, _ = self.store.paths('s')
        shard = self.root / 'vision.strata'
        shard.touch()
        for args, expected in ((['--vision', str(shard)], True),
                               (['--vision', 'missing.strata'], False),
                               (['--vision'], False), ([], False)):
            with self.subTest(args=args):
                config.write_text(json.dumps({'exe': 'strata-inkling.exe', 'args': args}), encoding='utf-8')
                info = model_info('s', catalog({'s': self.strata}, self.store)['s'])
                self.assertEqual(info['supports_vision'], expected)
                self.assertEqual(info['input_modalities'], ['text', 'image'] if expected else ['text'])


class LoadedProfileTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = pathlib.Path(self.directory.name)
        self.process = Mock()
        self.process.pid = 123
        self.process.create_time.return_value = 456
        self.process.is_running.return_value = True
        self.listener = lambda rows: self.process if rows else None
        self.processes = lambda: [(self.process, 'ninfer-server')]
        self.profile = dict(engine='infernix', model='dense', context=131072, slots=6,
                            exe='engine.exe', artifact='model.ninfer', args=['--kv-capacity', '262144'])
        self.record = dict(profile='n', exe='engine.exe', artifact='model.ninfer')
        self.owner = lambda: (self.process, self.record)
        self.process.cmdline.return_value = ['engine.exe', 'model.ninfer', '--model-id', 'dense',
                                             '--kv-capacity', '262144', '--config', 'auth-only.toml']
        self.status = {'loaded': True, 'model': 'flash', 'context': {'native': 131072},
                       'concurrency': {'serving': 4}}
        self.native_metrics = {'schema': 'infernix.telemetry/1', 'engine': {
            'model': 'dense', 'max_context': 131072, 'max_concurrency': 6}}
        self.health = {'status': 'ok'}
        self.fetch = Mock(side_effect=lambda path: {
            '/health': self.health, '/metrics?format=json': self.native_metrics,
            '/v1/status': self.status}[path])

    def loaded(self, profiles=None, owner=None):
        return loaded_profile(profiles or {'n': self.profile}, self.processes,
                              self.listener, owner or self.owner, self.fetch, self.root)

    def test_native_requires_matching_resident_launch(self):
        self.assertEqual(self.loaded(), 'n')
        self.health['status'] = 'loading'
        self.assertIsNone(self.loaded())
        self.health['status'] = 'ok'
        self.native_metrics['engine']['max_concurrency'] = 8
        self.assertIsNone(self.loaded())

    def test_pending_launch_changes_and_dead_process_are_not_loaded(self):
        self.profile['args'] = ['--kv-capacity', '229376']
        self.assertIsNone(self.loaded())
        self.profile['args'] = ['--kv-capacity', '262144']
        self.process.is_running.return_value = False
        self.assertIsNone(self.loaded())

    def test_lazy_strata_listener_is_active_but_not_loaded(self):
        profile = dict(engine='strata', model='flash', context=131072, slots=4, profile='four')
        profiles = {'s': profile}
        self.status['loaded'] = False
        no_native = lambda: None
        self.assertEqual(active_profile(profiles, self.processes, self.listener,
                                        no_native, self.fetch, self.root), 's')
        self.assertIsNone(self.loaded(profiles, no_native))
        self.status['loaded'] = True
        self.assertEqual(self.loaded(profiles, no_native), 's')

    def test_unavailable_health_does_not_report_loaded(self):
        self.fetch.side_effect = OSError('unavailable')
        self.assertIsNone(self.loaded())


    def test_malformed_health_or_metrics_fail_closed(self):
        self.fetch.side_effect = lambda path: None
        self.assertIsNone(self.loaded())
        self.fetch.side_effect = lambda path: []
        self.assertIsNone(self.loaded())

    def test_ninfer_resident_metadata_checks_stats_and_model(self):
        self.profile['engine'] = 'ninfer'
        stats = {'object': 'ninfer.stats', 'capacity': {'max_context': 131072, 'max_concurrency': 6}}
        models = {'data': [{'id': 'dense'}]}
        self.fetch.side_effect = lambda path: {'/stats': stats, '/v1/models': models, '/health': self.health}[path]
        self.assertEqual(self.loaded(), 'n')
        models['data'] = [{'id': 'different'}]
        self.assertIsNone(self.loaded())
        models['data'] = [{'id': 'dense'}]
        stats['capacity']['max_context'] = 32768
        self.assertIsNone(self.loaded())
