import valet_test_env  # noqa: F401
import json, pathlib, tempfile, unittest

from backends import basalt


class BasaltVersionConfigTests(unittest.TestCase):
    def profile(self, root, source):
        serve = pathlib.Path(root, "serve"); serve.mkdir(parents=True)
        (serve / "config.py").write_text(source, encoding="utf-8")
        exe = pathlib.Path(root, "bin", "basalt.exe")
        return {"exe": exe, "artifact": pathlib.Path(root, "m.basalt"), "model": "m", "context": 65536, "slots": 2,
                "basalt": {"model_settings": {}, "engine_settings": {}}}

    def test_pooled_basalt_gets_max_running_and_no_removed_keys(self):
        with tempfile.TemporaryDirectory() as root:
            entry = basalt.config(self.profile(root, 'MODEL_OPTIONS = frozenset({"max-running"})'))["models"][0]
        self.assertEqual(entry["max-running"], 2)
        self.assertNotIn("parallel", entry); self.assertNotIn("slot-full-context", entry)

    def test_older_basalt_keeps_parallel(self):
        with tempfile.TemporaryDirectory() as root:
            entry = basalt.config(self.profile(root, 'KEYS = {"parallel"}'))["models"][0]
        self.assertEqual((entry["parallel"], entry["slot-full-context"]), (2, True))
        self.assertNotIn("max-running", entry)


if __name__ == "__main__":
    unittest.main()
