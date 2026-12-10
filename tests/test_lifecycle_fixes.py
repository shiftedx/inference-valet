"""Regressions: reboot-safe stop stamps, admission deferrals, router locking, memory guard, graceful stop."""
import valet_test_env  # isolates config and state; keep first
import contextlib
import importlib.util
import json
import pathlib
import tempfile
import threading
import time
import unittest
import urllib.error
from unittest.mock import MagicMock, Mock, patch

import psutil

import ai_idle
import ai_ninfer
from ai_provider_runtime import ProfileRouter, ProfileUnavailable
from backends.base import file_digest

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('lifecycle_launcher', ROOT / 'ai-launcher.py')
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


class Fixture(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = pathlib.Path(directory.name)


class StopStampTests(Fixture):
    def write(self, stamp, boot=None):
        (self.root / ai_idle.STOP_STAMP).write_text(str(stamp))
        if boot is not None:
            (self.root / ai_idle.STOP_BOOT).write_text(str(boot))

    def test_stamp_from_previous_boot_never_cancels_or_delays(self):
        self.write(1, psutil.boot_time() - 3600)
        self.assertEqual(ai_idle.last_stop_ns(self.root), 0)
        (self.root / ai_idle.STOP_BOOT).unlink()
        self.write(time.monotonic_ns() + 10**15)  # Pre-upgrade stamp written before a reboot.
        self.assertEqual(ai_idle.last_stop_ns(self.root), 0)
        self.write('not a stamp')
        self.assertEqual(ai_idle.last_stop_ns(self.root), 0)

    def test_previous_versions_can_still_read_the_stamp(self):
        ai_idle.record_stop(self.root)
        legacy = int((self.root / ai_idle.STOP_STAMP).read_text())  # Exactly what older wrappers do.
        self.assertEqual(legacy, ai_idle.last_stop_ns(self.root))

    def test_stop_in_this_boot_cancels_later_starts_only(self):
        started = time.monotonic_ns()
        time.sleep(.02)
        ai_idle.record_stop(self.root)
        self.assertGreater(ai_idle.last_stop_ns(self.root), started)
        self.assertLess(ai_idle.last_stop_ns(self.root), time.monotonic_ns() + 1)

    def test_every_reader_uses_the_shared_helper(self):
        for name in ('ai-launcher.py', 'ai_ninfer.py', 'ai_idle.py'):
            source = (ROOT / name).read_text(encoding='utf-8')
            self.assertNotIn("'last-stop.txt'", source.replace("STOP_STAMP='last-stop.txt'", ''), name)
            self.assertNotIn("last-stop-boot", source.replace("STOP_BOOT='last-stop-boot.txt'", ''), name)


class DeferredLoadTests(Fixture):
    def entry(self):
        exe, artifact = self.root / 'llama-server.exe', self.root / 'model.gguf'
        for path in (exe, artifact):
            path.write_bytes(b'fixture')
        return dict(engine='llamacpp', label='Fixture', exe=str(exe), artifact=str(artifact), model='m', context=4096)

    def test_wrapper_reports_a_guard_refusal_as_a_deferral(self):
        guard = Mock()
        guard.load_reason.return_value = 'GPU workload busy: 90% utilization'
        out = []
        with patch.object(ai_ninfer, 'CONFIG', {'profiles': {'g': self.entry()}}), \
             patch.dict(ai_ninfer.os.environ, VALET_NINFER_STARTED='1'), patch.object(ai_ninfer, 'owned_process', return_value=None), \
             patch('ai_demand.Guard', return_value=guard), patch.object(ai_ninfer.subprocess, 'Popen') as start, \
             patch('builtins.print', side_effect=lambda *args, **_: out.append(' '.join(args))):
            self.assertEqual(ai_ninfer.run('g'), ai_ninfer.DEFERRED_EXIT)
        start.assert_not_called()
        self.assertEqual(out, [ai_ninfer.DEFERRED + 'GPU workload busy: 90% utilization'])

    def test_launcher_returns_a_clean_deferred_outcome(self):
        cfg = dict(label='Fixture', model='m', engine='llamacpp', context=4096, slots=1,
                   command=['python', 'ai_ninfer.py', 'g'], cwd=str(self.root))
        def start(command, **kwargs):
            kwargs['stdout'].write('noise\n' + ai_ninfer.DEFERRED + 'Gaming busy: game.exe\n')
            kwargs['stdout'].flush()
            return Mock(returncode=ai_ninfer.DEFERRED_EXIT, poll=Mock(return_value=ai_ninfer.DEFERRED_EXIT))
        sock = MagicMock()
        sock.__enter__.return_value.connect_ex.return_value = 1
        reports = []
        with patch.object(launcher, 'LOGS', self.root), patch.object(launcher, 'validate_profile', return_value=cfg), \
             patch.object(launcher, 'control_lock', side_effect=contextlib.nullcontext), \
             patch.object(launcher, 'servers', return_value=[]), patch.object(launcher, 'stop_all'), \
             patch.object(launcher.socket, 'socket', return_value=sock), patch.object(launcher, 'IDLE_SETTINGS'), \
             patch.object(launcher.subprocess, 'Popen', side_effect=start), \
             patch.object(launcher, 'fetch', side_effect=OSError('not listening')):
            result = launcher.start_profile('g', reports.append)
        self.assertEqual(result, dict(profile='g', cancelled=True, deferred='Gaming busy: game.exe'))
        self.assertIn('Load deferred: Gaming busy: game.exe', reports)

    def test_deferral_waits_without_counting_a_failure(self):
        policy = ai_idle.IdlePolicy(0)
        policy.deferred(10000)
        due, reason = policy.decide(10030, 99999, [], False, True, 'g', 0)
        self.assertFalse(due)
        self.assertIn('retry in', reason)
        self.assertTrue(policy.decide(10061, 99999, [], False, True, 'g', 0)[0])


class IssueRepeatTests(Fixture):
    def test_deferred_retries_record_one_issue_per_cause(self):
        import ai_demand
        import ai_issues
        with patch.object(ai_demand, 'STATE_DIR', self.root), patch.object(ai_issues, 'STATE_DIR', self.root):
            for utilization in (90, 91, 92):  # Each retry is a fresh wrapper with a fresh Guard.
                guard = ai_demand.Guard(detector=Mock(), gpu=Mock())
                guard.blocked('gpu_busy', f'GPU workload busy: {utilization}% utilization')
            self.assertEqual(len(list((self.root / 'issues').glob('*.json'))), 1)
            ai_demand.Guard(detector=Mock(), gpu=Mock()).blocked('ram_headroom', 'Available RAM: 1 GiB')
            self.assertEqual(len(list((self.root / 'issues').glob('*.json'))), 2)


class RouterLockTests(unittest.TestCase):
    def test_loading_releases_the_lock_and_waiters_still_time_out(self):
        loading, release = threading.Event(), threading.Event()
        current = {'value': None}
        def load(key):
            loading.set()
            release.wait(5)
            current['value'] = key
            return {}
        router = ProfileRouter(lambda _: current['value'], load, timeout=5)
        def first():
            with router.use('a', {}):
                pass
        thread = threading.Thread(target=first)
        thread.start()
        self.assertTrue(loading.wait(2))
        self.assertTrue(router.snapshot()['available'])
        router.timeout = .2
        started = time.monotonic()
        with self.assertRaises(ProfileUnavailable) as caught:
            with router.use('b', {}):
                pass
        self.assertEqual(caught.exception.code, 'model_wait_timeout')
        self.assertLess(time.monotonic() - started, 2)
        release.set()
        thread.join(5)
        self.assertEqual(current['value'], 'a')

    def test_no_load_mode_refuses_an_inactive_profile(self):
        loader = Mock()
        router = ProfileRouter(lambda _: 'a', loader)
        with self.assertRaises(ProfileUnavailable) as caught:
            with router.use('b', {}, load=False):
                pass
        self.assertEqual(caught.exception.code, 'model_not_loaded')
        loader.assert_not_called()
        with router.use('a', {}, load=False):
            self.assertEqual(router.snapshot()['in_flight'], 1)


class MemoryGuardTests(Fixture):
    def run_wrapper(self, hardware, **options):
        exe, artifact = self.root / 'llama-server.exe', self.root / 'model.gguf'
        for path in (exe, artifact):
            path.write_bytes(b'fixture')
        entry = dict(engine='llamacpp', label='Fixture', exe=str(exe), artifact=str(artifact), model='m', context=4096)
        guard = Mock(game_since=None)
        guard.load_reason.return_value = None
        guard.options = {**dict(poll_seconds=1, grace_seconds=5, guard_min_ram_gib=4, guard_min_commit_gib=2,
                                guard_stop_commit_gib=1, guard_low_seconds=3), **options}
        child = Mock(pid=1, returncode=0)
        child.poll.side_effect = [None, None, None, 0, 0, 0]
        process = Mock()
        process.create_time.return_value = 1.0
        process.cmdline.return_value = [str(exe)]
        process.exe.return_value = str(exe)
        process.children.return_value = []
        with patch.object(ai_ninfer, 'CONFIG', {'profiles': {'g': entry}}), patch.object(ai_ninfer, 'STATE_DIR', self.root), \
             patch.object(ai_ninfer, 'OWNER', self.root / 'owner.json'), patch.object(ai_ninfer, 'owned_process', return_value=None), \
             patch.dict(ai_ninfer.os.environ, VALET_NINFER_STARTED='1'), patch('ai_demand.Guard', return_value=guard), \
             patch('ai_telemetry.host_hardware', return_value=hardware), patch.object(ai_ninfer.time, 'sleep'), \
             patch.object(ai_ninfer.subprocess, 'Popen', return_value=child), \
             patch.object(ai_ninfer.psutil, 'Process', return_value=process):
            return ai_ninfer.run('g')

    def test_unknown_commit_headroom_is_not_low_memory(self):
        # Zero grace: the previous code treated missing commit data as low and stopped at once.
        self.assertEqual(self.run_wrapper({'ram_free_gib': 64, 'commit_free_gib': None}, guard_low_seconds=0), 0)

    def test_thresholds_come_from_admission_config(self):
        self.assertEqual(self.run_wrapper({'ram_free_gib': 8, 'commit_free_gib': 30}), 0)
        with self.assertRaisesRegex(RuntimeError, 'MEMORY GUARD'):
            self.run_wrapper({'ram_free_gib': 8, 'commit_free_gib': 30}, guard_min_ram_gib=16, guard_low_seconds=0)
        with self.assertRaisesRegex(RuntimeError, 'MEMORY GUARD'):
            self.run_wrapper({'ram_free_gib': 64, 'commit_free_gib': 3}, guard_stop_commit_gib=4)

    def test_defaults_keep_the_previous_limits(self):
        import ai_demand
        self.assertEqual({k: ai_demand.DEFAULTS[k] for k in ('guard_min_ram_gib', 'guard_min_commit_gib',
                          'guard_stop_commit_gib', 'guard_low_seconds')},
                         dict(guard_min_ram_gib=4, guard_min_commit_gib=2, guard_stop_commit_gib=1, guard_low_seconds=3))


class GracefulStopTests(Fixture):
    def record(self, command):
        runtime = self.root / 'basalt-run.json'
        runtime.write_text('{}')
        return dict(backend='basalt', command=command, runtime_config=str(runtime), runtime_sha256=file_digest(runtime))

    def process(self, command, listening=True):
        process = Mock()
        process.is_running.return_value = True
        process.cmdline.return_value = command
        process.children.return_value = []
        process.exe.return_value = command[0]
        process.create_time.return_value = 1.0
        process.net_connections.return_value = [Mock(status=psutil.CONN_LISTEN, laddr=Mock(ip='127.0.0.1', port=8080))] if listening else []
        return process

    def test_unload_is_never_sent_when_another_process_holds_the_port(self):
        from backends import basalt
        command = ['python.exe', 'launcher.py']
        process = self.process(command, listening=False)  # A foreign app owns port 8080.
        with patch.object(basalt, 'local_request') as request:
            basalt.backend.stop(process, self.record(command))
        request.assert_not_called()
        process.terminate.assert_called_once()

    def test_wrapper_leaves_the_graceful_stop_to_valet_after_a_stop(self):
        exe, artifact = self.root / 'basalt.exe', self.root / 'model.basalt'
        python = self.root / 'python.exe'
        for path in (exe, artifact, python):
            path.write_bytes(b'fixture')
        (self.root / 'serve').mkdir()
        (self.root / 'serve' / 'server.py').write_text('')
        entry = dict(engine='basalt', label='B', exe=str(exe), artifact=str(artifact), model='m', context=4096,
                     slots=1, auth=True, server_python=str(python))
        guard = Mock(game_since=None, options=dict(poll_seconds=1, grace_seconds=5, guard_min_ram_gib=0,
                     guard_min_commit_gib=0, guard_stop_commit_gib=0, guard_low_seconds=3))
        guard.load_reason.return_value = None
        child = Mock(pid=1)
        child.poll.side_effect = [None, None, 0, 0, 0]
        stopped = []
        with patch.object(ai_ninfer, 'CONFIG', {'profiles': {'b': entry}, 'api_key': 'fixture'}),              patch.object(ai_ninfer, 'STATE_DIR', self.root), patch.object(ai_ninfer, 'OWNER', self.root / 'owner.json'),              patch.object(ai_ninfer, 'owned_process', return_value=None), patch.object(ai_ninfer, 'verify_assets'),              patch.dict(ai_ninfer.os.environ, VALET_NINFER_STARTED='1'), patch('ai_demand.Guard', return_value=guard),              patch('ai_telemetry.host_hardware', return_value={'ram_free_gib': 64, 'commit_free_gib': 64}),              patch.object(ai_ninfer, 'last_stop_ns', side_effect=[0] + [2] * 9),              patch.object(ai_ninfer.subprocess, 'Popen', return_value=child),              patch.object(ai_ninfer.psutil, 'Process', return_value=self.process(['python.exe'])),              patch('backends.basalt.Basalt.stop', side_effect=lambda *a: stopped.append(a)),              patch.object(ai_ninfer, 'terminate_tree', side_effect=stopped.append):
            self.assertEqual(ai_ninfer.run('b'), 0)
        child.wait.assert_any_call(timeout=ai_ninfer.STOP_HANDOFF_SECONDS)
        self.assertEqual(stopped, [])  # The child exited during the handoff: no second stop at all.

    def test_unload_timeout_keeps_stop_all_within_its_wait(self):
        from backends import basalt
        self.assertLessEqual(basalt.UNLOAD_TIMEOUT, 5)
        self.assertLess(basalt.UNLOAD_TIMEOUT + ai_ninfer.STOP_HANDOFF_SECONDS, 30)

    def test_basalt_unloads_before_a_verified_terminate(self):
        from backends import basalt
        calls = []
        command = ['python.exe', 'launcher.py']
        process = self.process(command)
        process.terminate.side_effect = lambda: calls.append('terminate')
        with patch.object(basalt, 'local_request', side_effect=lambda path, body, timeout: calls.append(path)):
            basalt.backend.stop(process, self.record(command))
        self.assertEqual(calls, ['/unload', 'terminate'])

    def test_basalt_falls_back_when_unload_fails_and_rechecks_identity(self):
        from backends import basalt
        command = ['python.exe', 'launcher.py']
        process = self.process(command)
        with patch.object(basalt, 'local_request', side_effect=urllib.error.URLError('refused')):
            basalt.backend.stop(process, self.record(command))
        process.terminate.assert_called_once()
        changed = self.process(['other.exe'])
        with patch.object(basalt, 'local_request', return_value={'status': 'unloaded'}):
            basalt.backend.stop(changed, self.record(command))
        changed.terminate.assert_not_called()

    def test_launcher_stops_owned_engines_through_their_backend(self):
        process = Mock()
        record = {'backend': 'basalt'}
        with patch.object(launcher.ai_ninfer, 'owned_process', return_value=(process, record)), \
             patch.object(launcher.ai_ninfer, 'stop_owned') as stop:
            launcher.terminate_verified(process, 'ninfer-server')
        stop.assert_called_once_with(process, record)
        process.terminate.assert_not_called()


class HermeticTests(unittest.TestCase):
    def test_every_test_module_isolates_config_before_other_imports(self):
        for path in sorted((ROOT / 'tests').glob('test_*.py')):
            imports = [line for line in path.read_text(encoding='utf-8').splitlines()
                       if line.startswith(('import ', 'from '))]
            self.assertTrue(imports and imports[0].startswith('import valet_test_env'), path.name)

    def test_without_a_config_variable_state_goes_to_a_temporary_folder(self):
        import os
        import subprocess
        import sys
        env = {k: v for k, v in os.environ.items() if k != 'AI_PROFILES_CONFIG'}
        code = ('import valet_test_env, ai_config, tempfile, pathlib; print(ai_config.STATE_DIR); '
                'print(pathlib.Path(tempfile.gettempdir()).resolve() in ai_config.STATE_DIR.parents)')
        out = subprocess.run([sys.executable, '-c', code], cwd=ROOT / 'tests', env=env, capture_output=True,
                             text=True, timeout=60, check=True).stdout.splitlines()
        self.assertEqual(out[1], 'True', out)
        self.assertIn('valet-tests-', out[0])

    def test_a_config_pointing_at_live_state_is_refused(self):
        import os
        import subprocess
        import sys
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory(dir=ROOT) as live:
            (pathlib.Path(live) / 'idle-settings.json').write_text('{}')  # A non-temp folder used by Valet.
            config = pathlib.Path(directory) / 'config.json'
            config.write_text(json.dumps({'state_dir': live}))
            # The checkout itself may sit in the temp folder; give the child a separate one.
            scratch = pathlib.Path(directory) / 'tmp'
            scratch.mkdir()
            env = {**os.environ, 'AI_PROFILES_CONFIG': str(config), 'TMP': str(scratch), 'TEMP': str(scratch)}
            result = subprocess.run([sys.executable, '-c', 'import valet_test_env'], cwd=ROOT / 'tests',
                                    env=env, capture_output=True, text=True, timeout=60)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('not a live Valet state folder', result.stderr)


class ValidationMessageTests(unittest.TestCase):
    def test_missing_interpreter_message_names_the_right_python(self):
        native = dict(engine='basalt', command=['C:/missing/python.exe'], label='B')
        strata = dict(engine='strata', command=['C:/missing/python.exe'], label='S')
        with patch.dict(launcher.PROFILES, {'n': native, 's': strata}):
            with self.assertRaisesRegex(ValueError, "Valet's Python"):
                launcher.validate_profile('n')
            with self.assertRaisesRegex(ValueError, 'Strata Python'):
                launcher.validate_profile('s')


if __name__ == '__main__':
    unittest.main()
