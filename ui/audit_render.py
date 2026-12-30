#!/usr/bin/python3
"""Render only the application's own mock widgets, not the physical display."""
import argparse, pathlib
from gi.repository import GLib
from power_manager import App, Adw, Gtk, Gdk
import power_manager as pm
import gi
gi.require_version('Gsk','4.0')
from gi.repository import Gsk
p=argparse.ArgumentParser()
p.add_argument('--theme',choices=['light','dark'],required=True)
p.add_argument('--page',choices=['overview','activity','protection'],default='overview')
p.add_argument('--vanilla',action='store_true')
p.add_argument('--out',type=pathlib.Path,required=True)
args=p.parse_args()
if args.vanilla:
 old_mock=pm.mock
 def vanilla_mock():
  b,g,s,d=old_mock()
  b.update(pct=62, temp_c=None, health_pct=None, cycle_count=None,health_state=None,usb_protocol={'type':'AC'},capabilities={'battery':True,'erhai':False,'temperature':False,'power':True,'health_pct':False,'health_state':False,'cycle_count':False,'charge_limit':False,'protocol':True,'wakeup':False,'suspend_stats':True,'cpu_cooling':False,'cpu_caps':False})
  s={'erhai':False,'cap':None,'wanted_cap':None}
  return b,g,s,d
 pm.mock=vanilla_mock
class Audit(App):
 def __init__(self):
  super().__init__(True)
 def do_activate(self):
  super().do_activate()
  Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK if args.theme=='dark' else Adw.ColorScheme.FORCE_LIGHT)
  w=self.get_active_window()
  w.nav.select_row(w.nav.get_row_at_index(['overview','activity','protection'].index(args.page)))
  def snap():
   paint=Gtk.WidgetPaintable.new(w)
   width,height=w.get_width(),w.get_height()
   snapshot=Gtk.Snapshot.new();paint.snapshot(snapshot,width,height)
   node=snapshot.to_node()
   texture=w.get_renderer().render_texture(node,None)
   assert texture.save_to_png(str(args.out))
   print(f'{width}x{height} {args.out}',flush=True)
   self.quit()
   return False
  GLib.timeout_add(850,snap)
Audit().run([])
