import valet_test_env  # isolates config and state; keep first
import json
import pathlib
import tempfile
import unittest
from unittest.mock import Mock, patch

import backends.llamacpp as llama
import ai_ninfer as native
from ai_provider_runtime import catalog, loaded_profile


class LlamaCppTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        self.exe = self.root/'llama-server.exe'
        self.artifact = self.root/'model.gguf'
        self.draft = self.root/'draft.gguf'
        for p in (self.exe, self.artifact, self.draft):
            p.write_bytes(b'fixture; not executable')
        self.entry = dict(engine='llamacpp', label='Local GGUF', exe=str(self.exe), artifact=str(self.artifact),
                          model='gguf-fixture', context=262144, slots=1, auth=True,
                          args=['--spec-type', 'draft-dflash', '--spec-draft-model', str(self.draft),
                                '--spec-draft-n-max', '7', '--n-predict', '32768', '--reasoning-budget', '8192'])
        self.config = {'ninfer_profiles': {'g': self.entry}, 'strata_api_key': 'private-fixture-token'}
        self.patcher = patch.object(native, 'CONFIG', self.config)
        self.patcher.start(); self.addCleanup(self.patcher.stop)

    def profile(self):
        return native.descriptors(pathlib.Path('python.exe'))['g']







    def test_catalog_describes_fixed_slot_pool_and_text_only_input(self):
        profile = self.profile()
        info = catalog({'g': profile}, Mock())['g']
        self.assertFalse(info['kv_shared'])
        self.assertEqual(info['kv_cache_tokens_per_slot'], 262144)
        self.assertEqual(info['kv_cache_tokens'], 262144)
        self.assertEqual(info['default_max_output_tokens'], 32768)
        self.assertEqual(info['max_output_tokens'], 262144)
        self.assertEqual(info['input_modalities'], ['text'])




if __name__ == '__main__':
    unittest.main()
