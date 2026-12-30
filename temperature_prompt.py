#!/usr/bin/python3
"""Transient temperature acknowledgement window. No sysfs or policy writes."""
import argparse
import sys
import gi
gi.require_version('Gtk','4.0');gi.require_version('Adw','1')
from gi.repository import Gtk,Adw,Gio,Gdk
from temperature_alarm import message

class Prompt(Adw.Application):
    def __init__(self,kind,temp,threshold,test):
        super().__init__(application_id='io.erhai.TemperaturePrompt',flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.title,self.body=message(kind,temp,threshold,test);self.acknowledged=False
    def do_activate(self):
        win=self.get_active_window()
        if win:win.present();return
        win=Adw.ApplicationWindow(application=self,title=self.title,default_width=460,default_height=300)
        win.set_resizable(False);win.connect('close-request',lambda *_:not self.acknowledged)
        toolbar=Adw.ToolbarView();header=Adw.HeaderBar(show_start_title_buttons=False,show_end_title_buttons=False);toolbar.add_top_bar(header)
        box=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=16);box.set_margin_start(28);box.set_margin_end(28);box.set_margin_top(10);box.set_margin_bottom(28)
        img=Gtk.Image.new_from_icon_name('dialog-warning-symbolic');img.set_pixel_size(64);img.add_css_class('temperature-danger');box.append(img)
        title=Gtk.Label(label=self.title,wrap=True,justify=Gtk.Justification.CENTER);title.add_css_class('title-1');title.add_css_class('temperature-danger');box.append(title)
        body=Gtk.Label(label=self.body,wrap=True,justify=Gtk.Justification.CENTER);body.set_max_width_chars(44);box.append(body)
        ok=Gtk.Button(label='OK');ok.add_css_class('suggested-action');ok.set_halign(Gtk.Align.CENTER);ok.set_size_request(120,44)
        def acknowledge(*_):self.acknowledged=True;win.close();self.quit()
        ok.connect('clicked',acknowledge);box.append(ok);win.set_default_widget(ok)
        toolbar.set_content(box);win.set_content(toolbar)
        css=Gtk.CssProvider();css.load_from_data(b'.temperature-danger { color: @error_color; }')
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(),css,Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        # Whichever placement/focus GNOME authorizes, clicks in other windows
        # never acknowledge this warning; only the OK button does.
        win.present()

def main():
    p=argparse.ArgumentParser();p.add_argument('kind',choices=['low','high']);p.add_argument('temp',type=float);p.add_argument('threshold',type=int);p.add_argument('--test',action='store_true');a=p.parse_args()
    return Prompt(a.kind,a.temp,a.threshold,a.test).run([])
if __name__=='__main__':sys.exit(main())
