import valet_test_env  # isolates config and state; keep first
import importlib.util
import pathlib
import sys
import tkinter as tk
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location('launcher_ui_layout', ROOT / 'ai-launcher.py')
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)
from profile_fixtures import configure_launcher
configure_launcher(launcher)


class LayoutTests(unittest.TestCase):













    def test_compact_dashboard_keeps_controls_and_six_metrics_visible_without_scroll(self):
        real_tk = tk.Tk
        for scale in (1, 1.5, 2):
            with self.subTest(scale=scale):
                def scaled_root():
                    root = real_tk()
                    root.tk.call('tk', 'scaling', (96 / 72) * scale)
                    return root
                with patch.object(tk, 'Tk', side_effect=scaled_root):
                    app = launcher.LauncherUI(enable_tray=False, observe=False)
                try:
                    app.current = 'strata-128k'
                    app.status.set('Running: Strata')
                    app.update_controls()
                    app.performance.update({'last_speed': 42.5, 'last_prefill': 1200,
                                            'ttft_ms': 850, 'running': 1, 'queued': 2,
                                            'hardware': {'gpu_mem_used': 12 * 2**30, 'gpu_mem_total': 24 * 2**30,
                                                         'ram_used': 16 * 2**30, 'ram_total': 64 * 2**30,
                                                         'ram_free_gib': 48}})
                    app.window.update()
                    self.assertLessEqual(app.window.winfo_height(), round(610 * scale))
                    top = app.dashboard_canvas.winfo_rooty()
                    bottom = top + app.dashboard_canvas.winfo_height()
                    readings = list(app.performance.metric_widgets.values())
                    self.assertEqual(len(readings), 6)
                    content=app.dashboard_canvas.winfo_children()[0]
                    fits=content.winfo_reqheight()<=app.dashboard_canvas.winfo_height()
                    for control in (app.picker, app.start_button, app.stop_button,
                                    app.auto_control, app.performance.graph,
                                    app.performance.details_button, *app.performance.plots.values(), app.performance.context_graph, *readings):
                        self.assertTrue(control.winfo_ismapped())
                        if fits:
                            self.assertGreaterEqual(control.winfo_rooty(), top)
                            self.assertLessEqual(control.winfo_rooty() + control.winfo_height(), bottom)
                    if fits:self.assertEqual(app.dashboard_canvas.yview(), (0.0, 1.0))
                    else:
                        self.assertLess(app.dashboard_canvas.yview()[1],1)
                        app.dashboard_canvas.yview_moveto(1);app.window.update()
                        self.assertLessEqual(app.performance.details_button.winfo_rooty()+app.performance.details_button.winfo_height(),bottom)
                        app.dashboard_canvas.yview_moveto(0)
                    app.status.set('Action failed: Free GPU memory and try loading this model again.')
                    app.update_controls()
                    app.performance.update({'hardware': {'ram_free_gib': 2, 'commit_free_gib': 3}})
                    app.window.update()
                    if content.winfo_reqheight()<=app.dashboard_canvas.winfo_height():
                        self.assertEqual(app.dashboard_canvas.yview(), (0.0, 1.0))
                    else:
                        app.dashboard_canvas.yview_moveto(1);app.window.update()
                        self.assertLessEqual(app.performance.details_button.winfo_rooty()+app.performance.details_button.winfo_height(),bottom)
                finally:
                    app.quit()

    def test_details_grow_window_and_restore_geometry(self):
        app = launcher.LauncherUI(enable_tray=False, observe=False)
        try:
            app.window.update()
            before = app.window.geometry()
            app.performance.toggle_details()
            app.window.update()
            content = app.dashboard_canvas.winfo_children()[0]
            if content.winfo_reqheight() <= app.dashboard_canvas.winfo_height():
                self.assertEqual(app.dashboard_canvas.yview(), (0.0, 1.0))
            else:
                # Growth may stop partway at the desktop work-area limit.
                self.assertLess(app.dashboard_canvas.yview()[1], 1)
                app.dashboard_canvas.yview_moveto(1);app.window.update()
                self.assertEqual(app.dashboard_canvas.yview()[1], 1)
            self.assertFalse(hasattr(app.performance, 'detail_canvas'))
            self.assertEqual(len(app.performance.details), 18)
            bottom = app.dashboard_canvas.winfo_rooty()+app.dashboard_canvas.winfo_height()
            for row in app.performance.technical_body.winfo_children():
                if row.winfo_ismapped():self.assertLessEqual(row.winfo_rooty()+row.winfo_height(), bottom)
            app.performance.toggle_details()
            app.window.update()
            self.assertEqual(app.window.geometry(), before)
        finally:
            app.quit()




    def test_backend_status_tracks_loading_target_then_running_profile(self):
        import time
        app=launcher.LauncherUI(enable_tray=False,observe=False)
        try:
            strata,infernix=app.keys[:2]
            profiles={**launcher.PROFILES,
                      strata:{**launcher.PROFILES[strata],'engine':'strata'},
                      infernix:{**launcher.PROFILES[infernix],'engine':'infernix'}}
            with patch.object(launcher,'PROFILES',profiles):
                app.current=strata
                app.selected.set(launcher.PROFILE_NAMES[infernix])
                app.latest_performance={'sampled':time.monotonic(),
                                        'activity':{'engine':'strata','state':'ready','title':'Ready'}}
                app.show_popup(anchor=(100,100))
                app.active.add('start')
                app.refresh_display()
                for panel in (app.performance,app.popup_performance):
                    self.assertEqual(panel.activity_title.get(),'Infernix · Loading model…')
                app.active.clear()
                app.current=infernix
                app.selected.set(launcher.PROFILE_NAMES[strata])
                app.latest_performance={'sampled':time.monotonic(),
                                        'activity':{'engine':'infernix','state':'ready','title':'Ready'}}
                app.refresh_display()
                for panel in (app.performance,app.popup_performance):
                    self.assertEqual(panel.activity_title.get(),'Infernix · Ready')
                app.current=strata
                app.latest_performance={}
                app.refresh_display()
                self.assertEqual(app.performance.activity_title.get(),'Strata · Ready')
        finally:
            app.active.clear()
            app.quit()

    def test_provider_loading_events_update_dashboard_and_clear_busy_state(self):
        app=launcher.LauncherUI(enable_tray=False,observe=False)
        try:
            key=app.keys[0]
            profiles={**launcher.PROFILES,key:{**launcher.PROFILES[key],'engine':'infernix'}}
            with patch.object(launcher,'PROFILES',profiles):
                app.events.put(('provider-start',key));app.poll()
                self.assertIn('provider',app.active)
                self.assertEqual(app.performance.activity_title.get(),'Infernix · Loading model…')
                app.events.put(('provider-finished',(key,{'profile':key},None)));app.poll()
                self.assertFalse(app.active)
                self.assertEqual(app.current,key)
                self.assertEqual(app.performance.activity_title.get(),'Infernix · Ready')
                with patch.object(app,'notify_issue'),patch.object(launcher,'record_issue'):
                    app.events.put(('provider-start',key))
                    app.events.put(('provider-finished',(key,None,'Startup cancelled')))
                    app.poll()
                self.assertFalse(app.active)
                self.assertIsNone(app.current)
                self.assertIn('Action failed',app.status.get())
        finally:
            app.active.clear();app.quit()










if __name__ == '__main__':
    unittest.main()
