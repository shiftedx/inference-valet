import valet_test_env  # isolates config and state; keep first
import importlib.util
import pathlib
import sys
import tkinter as tk
import unittest

sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from ai_telemetry import PerformancePanel


class DetailsScrollingTests(unittest.TestCase):
 def setUp(self):
  self.root=tk.Tk()
  # Keep the standalone table mapped on hosted desktops with a short work area.
  self.root.maxsize(10000,10000);self.root.geometry('1000x1050')
  self.panel=PerformancePanel(self.root);self.panel.pack(fill='both',expand=True)
  self.groups=[{'title':'Engine settings','rows':[{'label':f'Setting {i}','value':'A very long value '+('setting '*30),'source':'Reported'} for i in range(70)]}]
  self.panel.update_engine_details(self.groups)
  self.panel.toggle_details();self.root.update()

 def tearDown(self):self.root.destroy()

 def wheel(self,table,delta):
  table.event_generate('<MouseWheel>',delta=delta);self.root.update()

 def test_tables_scroll_directly_without_scrollbar_widgets(self):
  self.assertEqual(len(self.panel.detail_tables),3)
  for table in self.panel.detail_tables:
   self.assertFalse(any('Scrollbar' in child.winfo_class() for child in table.master.winfo_children()))
  table=self.panel.engine_table
  self.wheel(table,-120)
  self.assertGreater(table.yview()[0],0)
  self.wheel(table,120)
  self.assertEqual(table.yview()[0],0)






if __name__=='__main__':unittest.main()
