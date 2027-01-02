#!/usr/bin/python3
import argparse, datetime, sys, threading, io, time, json, os, re
# GTK uses small, short-lived allocations; reserve THP for workloads that need it.
# This is a per-process opt-in optimization, never a system/kernel setting.
# Failure on unsupported kernels leaves the native renderer and protections intact.
if __name__ == '__main__' and sys.platform == 'linux' and os.environ.get('ERHAI_UI_THP') != 'default':
    try:
        import ctypes
        prctl = ctypes.CDLL(None, use_errno=True).prctl
        prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
        prctl.restype = ctypes.c_int
        # Linux PR_SET_THP_DISABLE: disable transparent huge pages only for this process.
        prctl(41, 1, 0, 0, 0)
    except (AttributeError, OSError, ImportError):
        pass
# Let GTK select its native renderer rather than forcing software rendering.
# GSK_RENDERER remains available as an explicit opt-in troubleshooting override.
import cairo
from pathlib import Path
import gi
gi.require_version('Gtk','4.0'); gi.require_version('Adw','1')
from gi.repository import Gtk, Adw, GLib, Gdk, Gio, Pango
try:
    gi.require_version('GioUnix','2.0')
    from gi.repository import GioUnix
    DesktopAppInfo=GioUnix.DesktopAppInfo
except (ImportError,ValueError):
    DesktopAppInfo=Gio.DesktopAppInfo
from model import live, history, mock, DEFAULT, last_fastcharge_observation, wake_display, daily_app_usage, preferred_runtime
from charge_control import apply_local, UPSTREAM_DEFAULTS
from temperature_alarm import load as load_alarm, save as save_alarm, alert_user as notify_alarm, message as alarm_message

def upower_display_properties():
    """One bounded read on the existing refresh worker; no subprocess/timer."""
    try:
        bus=Gio.bus_get_sync(Gio.BusType.SYSTEM,None)
        reply=bus.call_sync('org.freedesktop.UPower','/org/freedesktop/UPower/devices/DisplayDevice',
            'org.freedesktop.DBus.Properties','GetAll',GLib.Variant('(s)',('org.freedesktop.UPower.Device',)),
            GLib.VariantType.new('(a{sv})'),Gio.DBusCallFlags.NO_AUTO_START,700,None)
        return reply.unpack()[0]
    except (GLib.Error,TypeError,AttributeError):return None


def label(text='', cls=None, wrap=False):
    l=Gtk.Label(label=text,xalign=0,wrap=wrap)
    if cls: l.add_css_class(cls)
    if wrap:l.set_wrap_mode(Pango.WrapMode.WORD_CHAR);l.set_ellipsize(Pango.EllipsizeMode.NONE)
    return l

def info_button(explanation):
    """Hover tooltip plus a tap-friendly native popover for touchscreens."""
    b=Gtk.MenuButton(icon_name='dialog-information-symbolic',has_frame=False)
    b.set_valign(Gtk.Align.CENTER);b.set_tooltip_text(explanation)
    def create_popup(button,*_):
        if button.get_popover() is not None:return
        pop=Gtk.Popover()
        text=label(explanation,wrap=True);text.set_max_width_chars(42)
        for m in ('top','bottom','start','end'):getattr(text,'set_margin_'+m)(12)
        pop.set_child(text);button.set_popover(pop)
    b.set_create_popup_func(create_popup)
    return b

def heading_info(title,explanation,cls='title-3'):
    row=Gtk.Box(spacing=6);title_label=label(title,cls,True);title_label.set_hexpand(True)
    row.append(title_label);row.append(info_button(explanation));return row

def section(title, subtitle=None):
    box=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=8)
    box.append(heading_info(title,subtitle,'title-2') if subtitle else label(title,'title-2'))
    return box

def fmt(v,suffix='',precision=1):
    return '—' if v is None else f'{v:.{precision}f}{suffix}'

class Plot(Gtk.Picture):
    def __init__(self, field, limits, suffix, color, compact=False):
        super().__init__(); self.field=field;self.limits=limits;self.suffix=suffix;self.color=color;self.data={};self.compact=compact
        self.set_size_request(-1,165);self.set_can_shrink(True);self.set_content_fit(Gtk.ContentFit.CONTAIN);self.set_hexpand(True)
    def update(self,d):
        self.data=d
        width,height=(375,185) if self.compact else (760,205)
        surface=cairo.ImageSurface(cairo.FORMAT_ARGB32,width,height)
        cr=cairo.Context(surface)
        self.draw(None,cr,width,height)
        # Avoid PNG compression/decompression for every chart refresh.
        # Cairo ARGB32 uses native-endian premultiplied pixels.
        surface.flush()
        fmt=(Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED if sys.byteorder=='little'
             else Gdk.MemoryFormat.A8R8G8B8_PREMULTIPLIED)
        pixels=GLib.Bytes.new(bytes(surface.get_data()))
        self.set_paintable(Gdk.MemoryTexture.new(width,height,fmt,pixels,surface.get_stride()))
    def release(self):
        self.data={};self.set_paintable(None)
    def draw(self,_,cr,w,h):
        if w<100 or h<70:return
        left,right,top,bottom=52,w-15,12,h-34
        dark=Adw.StyleManager.get_default().get_dark()
        fg=(.88,.91,.94) if dark else (.16,.20,.24)
        rows=self.data.get('rows',[])
        low,high=self.limits
        if self.field=='w':
            vals=[r['battery'].get('w') for r in rows]
            vals=[v for v in vals if isinstance(v,(int,float))]
            bound=max(10,max((abs(v) for v in vals),default=0))
            low,high=-bound,bound
        def y(v): return bottom-(v-low)/(high-low)*(bottom-top)
        st,en=self.data.get('start',0),self.data.get('end',1)
        def x(t): return left+(t-st)/max(en-st,1)*(right-left)
        cr.set_line_width(1);cr.set_font_size(14)
        for i in range(5):
            v=low+(high-low)*i/4;yy=y(v)
            cr.set_source_rgba(*fg,.12);cr.move_to(left,yy);cr.line_to(right,yy);cr.stroke()
            cr.set_source_rgb(*fg);cr.move_to(0,yy+4);cr.show_text(f'{v:.0f}{self.suffix}')
        # Only shade charger intervals when both adjacent observations agree.
        for a,b in zip(rows,rows[1:]):
            if b['ts']-a['ts']<=180 and a['battery'].get('online')==b['battery'].get('online')==1:
                cr.set_source_rgba(.18,.71,.47,.12);cr.rectangle(x(a['ts']),top,max(0,x(b['ts'])-x(a['ts'])),bottom-top);cr.fill()
        prev=None
        cr.set_source_rgb(*self.color);cr.set_line_width(2.3)
        for r in rows:
            val=r['battery'].get(self.field)
            if not isinstance(val,(int,float)) or not low<=val<=high:
                prev=None;continue
            xx,yy=x(r['ts']),y(val)
            if prev is not None and r['ts']-prev[0]<=180:
                cr.move_to(prev[1],prev[2]);cr.line_to(xx,yy);cr.stroke()
            else:
                cr.arc(xx,yy,2,0,6.283);cr.fill()
            prev=(r['ts'],xx,yy)
        cr.set_source_rgb(*fg)
        for fraction in ((0,.5,1) if self.compact else (0,.25,.5,.75,1)):
            t=st+(en-st)*fraction;s=datetime.datetime.fromtimestamp(t).strftime('%H:%M')
            cr.move_to(min(right-30,max(left,x(t)-12)),h-7);cr.show_text(s)
        if not rows:
            cr.set_source_rgba(*fg,.65);cr.move_to(left+10,(top+bottom)/2);cr.show_text('No history yet — waiting for telemetry.')

def card(spacing=12):
    b=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=spacing)
    b.add_css_class('power-card');return b

def icon(name,size=20):
    i=Gtk.Image.new_from_icon_name(name);i.set_pixel_size(size);return i

def group(title,description=None):
    g=Adw.PreferencesGroup(title=title)
    if description:g.set_header_suffix(info_button(description))
    return g

def action(title,sub=None,value=None):
    r=Adw.ActionRow(title=GLib.markup_escape_text(title))
    if sub:r.set_subtitle(GLib.markup_escape_text(sub))
    if value is not None:
        l=label(value,'numeric');l.set_halign(Gtk.Align.END);r.add_suffix(l)
        return r,l
    return r

class Window(Adw.ApplicationWindow):
    def __init__(self,app,smoke=False):
        super().__init__(application=app,title='Erhai Battery Manager',default_width=1040,default_height=760)
        self.smoke=smoke;self.busy=False;self.closed=False;self.hours=24
        self.history_cache=None;self.history_updated=0;self.history_hours=None
        self.upower_cache=None;self.upower_updated=0;self.upower_battery=None
        self.apps_busy=False;self.apps_key=None;self.apps_updated=0;self.app_day=datetime.date.today();self.apps_icons={};self.apps_pending=False;self.apps_signature=None
        self.pref_path=Path.home()/'.config/erhai-power-manager/ui.json'
        try: self.refresh_interval=int(json.loads(self.pref_path.read_text()).get('refresh_seconds',5))
        except (OSError,ValueError,TypeError):self.refresh_interval=5
        if self.refresh_interval not in (2,5,10,30):self.refresh_interval=5
        self.timer_id=None
        self.stack=Gtk.Stack(transition_type=Gtk.StackTransitionType.NONE)
        self.pages={}
        sidebar=Adw.ToolbarView()
        sideheader=Adw.HeaderBar();sideheader.set_title_widget(Adw.WindowTitle(title='Battery Manager'))
        sidebar.add_top_bar(sideheader)
        sidebox=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=10)
        sidebox.set_margin_top(10);sidebox.set_margin_bottom(12);sidebox.set_margin_start(10);sidebox.set_margin_end(10)
        nav=Gtk.ListBox(selection_mode=Gtk.SelectionMode.BROWSE);nav.add_css_class('navigation-sidebar');nav.add_css_class('erhai-nav')
        self.nav=nav;self.sidebar_values={};self.nav_rows={}
        for key,title,ic,description in [
            ('overview','Battery','battery-symbolic','Live status'),
            ('activity','Activity','utilities-system-monitor-symbolic','Wakeups and events'),
            ('apps','Apps','view-app-grid-symbolic','Daily app usage'),
            ('protection','Protection','security-high-symbolic','Charging limits')]:
            row=Gtk.ListBoxRow();row.key=key;row.add_css_class('erhai-nav-row')
            shell=Gtk.Box(spacing=12);shell.set_margin_top(10);shell.set_margin_bottom(10);shell.set_margin_start(8);shell.set_margin_end(8)
            shell.append(icon(ic,26))
            col=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=3);col.append(label(title,'heading'))
            sub=label(description,'caption');col.append(sub);self.sidebar_values[key]=sub;col.set_hexpand(True)
            shell.append(col);row.set_child(shell);nav.append(row);self.nav_rows[key]=row
        sidebox.append(nav)
        spacer=Gtk.Box();spacer.set_vexpand(True);sidebox.append(spacer)
        sidebar.set_content(sidebox)
        content=Adw.ToolbarView()
        header=Adw.HeaderBar();self.title=Adw.WindowTitle(title='Battery',subtitle='OnePlus Erhai');header.set_title_widget(self.title)
        refresh=Gtk.Button(icon_name='view-refresh-symbolic',tooltip_text='Refresh');refresh.connect('clicked',lambda *_: self.refresh(force=True));header.pack_end(refresh)
        speed=Gtk.DropDown.new_from_strings(['2 s','5 s','10 s','30 s']);speed.set_selected((2,5,10,30).index(self.refresh_interval));speed.set_tooltip_text('Live battery refresh interval');speed.connect('notify::selected',lambda w,_:self.set_refresh(w.get_selected()));header.pack_end(speed)
        content.add_top_bar(header);content.set_content(self.stack)
        self.split=Adw.NavigationSplitView(sidebar=Adw.NavigationPage(child=sidebar,title='Battery Manager'),content=Adw.NavigationPage(child=content,title='Battery'))
        self.split.set_min_sidebar_width(205);self.split.set_max_sidebar_width(250);self.set_content(self.split)
        bp=Adw.Breakpoint.new(Adw.BreakpointCondition.parse('max-width: 650sp'))
        bp.add_setter(self.split,'collapsed',True);self.add_breakpoint(bp)
        nav.connect('row-selected',self.select_page)
        overview=self.page('overview','Battery');details=self.page('activity','Activity');apps_page=self.page('apps','Apps');protection=self.page('protection','Protection')
        self.build_apps_page(apps_page)
        # Hero: primary metric first, status and temperature visible without scrolling.
        hero=card(10);hero.add_css_class('hero-card')
        h=Gtk.Box(spacing=14);h.append(icon('battery-good-symbolic',38))
        titlecol=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=2)
        titlecol.append(label('Battery level','dim-label'));self.pct=label('—','hero-value');titlecol.append(self.pct);self.runtime_label=label('Calculating…','heading');titlecol.append(self.runtime_label);titlecol.set_hexpand(True);h.append(titlecol)
        self.pill=label('Reading…','status-pill');self.pill.set_valign(Gtk.Align.CENTER);h.append(self.pill);hero.append(h)
        self.progress=Gtk.ProgressBar();self.progress.add_css_class('battery-progress');hero.append(self.progress)
        self.status=label('Reading…','dim-label',True);hero.append(self.status);self.protocol=label('Protocol: reading…','dim-label',True);hero.append(self.protocol);overview.append(hero)
        # Two uncluttered metric tiles.
        self.cards={};self.metric_cards={};self.metric_titles={}
        grid=Gtk.Grid(column_spacing=14,row_spacing=14,column_homogeneous=True)
        for i,(key,text,ic) in enumerate([('temp','Battery temperature','weather-clear-symbolic'),('w','Net battery power','power-profile-balanced-symbolic')]):
            c=card(8);c.set_hexpand(True);top=Gtk.Box(spacing=9);top.append(icon(ic))
            title=label(text,'dim-label',True);title.add_css_class('metric-heading');title.set_hexpand(True);title.set_valign(Gtk.Align.CENTER)
            title.set_size_request(-1,32);self.metric_titles[key]=title;top.append(title);c.append(top)
            value=label('—','metric-value');c.append(value);grid.attach(c,i,0,1,1);self.cards[key]=value;self.metric_cards[key]=c
        overview.append(grid)
        history_head=Gtk.Box(spacing=12);name=label('History','title-3');name.set_hexpand(True);history_head.append(name);history_head.append(info_button('Green shading means the charger was connected at both sampled endpoints. Gaps indicate missing data.'))
        self.range_sel=Gtk.DropDown.new_from_strings(['1 hour','6 hours','24 hours']);self.range_sel.set_selected(2);self.range_sel.connect('notify::selected',lambda w,_:self.range_changed(w.get_selected()));history_head.append(self.range_sel);overview.append(history_head)
        plots=Gtk.Box(spacing=14,homogeneous=True)
        hist=card(8);hist.append(label('Battery level','heading'));self.chart=Plot('pct',(0,100),'%',(.20,.75,.49),compact=True);hist.append(self.chart);plots.append(hist)
        temp_hist=card(8);self.temp_history_card=temp_hist;temp_hist.append(label('Battery temperature history','heading',True));self.temp_chart=Plot('temp_c',(0,50),'°',(.92,.58,.23),compact=True);temp_hist.append(self.temp_chart);plots.append(temp_hist)
        overview.append(plots)
        narrow=Adw.Breakpoint.new(Adw.BreakpointCondition.parse('max-width: 900sp'))
        narrow.add_setter(plots,'orientation',Gtk.Orientation.VERTICAL);self.add_breakpoint(narrow)
        self.history_note=label('Collecting samples…','dim-label',True);overview.append(self.history_note)
        trends=card();self.power_history_card=trends;trends.append(heading_info('Net battery power history','Positive means charge into the battery; negative means battery drain. It is not adapter input power.'));self.power_chart=Plot('w',(-15,15),'W',(.29,.58,.90));trends.append(self.power_chart)
        overview.append(trends)
        health=group('Battery information','Actual driver-reported data. Not reported means unavailable, not zero.')
        self.health_group=health;self.health_fields={};self.health_rows={}
        for key,title in [('health_pct','Battery health'),('cycle_count','Cycle count'),('health_state','Health status')]:
            r,l=action(title,value='Not reported');health.add(r);self.health_fields[key]=l;self.health_rows[key]=r
        overview.append(health)
        self.guard_banner=Adw.Banner(title='Additional thermal observer');self.guard_banner.set_revealed(False);overview.append(self.guard_banner)
        self.danger_box=Gtk.Box(spacing=10);self.danger_box.add_css_class('danger-banner')
        self.danger_box.append(icon('dialog-warning-symbolic',24))
        self.danger_label=label('',wrap=True);self.danger_label.set_hexpand(True);self.danger_box.append(self.danger_label)
        self.danger_box.set_visible(False)
        overview.prepend(self.danger_box)
        # Activity page
        act_header=Gtk.Box(spacing=12);act_title=label('Battery activity','title-2');act_title.set_hexpand(True);act_header.append(act_title)
        self.act_range=Gtk.DropDown.new_from_strings(['1 hour','6 hours','24 hours']);self.act_range.set_selected(2);self.act_range.connect('notify::selected',lambda w,_:self.range_changed(w.get_selected()));act_header.append(self.act_range);details.append(act_header)
        energy=card();energy.append(heading_info('Energy flow','Estimated net battery energy in valid sampled intervals only. Energy used is not total charger or system consumption.'))
        flow=Gtk.Grid(column_spacing=18,column_homogeneous=True)
        for i,(title,key,style) in enumerate([('Energy added','in','success'),('Energy used','out','dim-label')]):
            box=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=4);box.append(label(title,'dim-label'))
            l=label('—','metric-value');box.append(l);setattr(self,'energy_'+key,l);flow.attach(box,i,0,1,1)
        energy.append(flow);self.coverage=label('Valid sampled intervals only.','dim-label',True);energy.append(self.coverage);details.append(energy)
        suspend=group('Suspend','Changes in the kernel counters during this period.');self.suspend_group=suspend
        r,self.suspend_ok=action('Successful suspend cycles',value='—');suspend.add(r)
        r,self.suspend_fail=action('Failed suspend attempts',value='—');suspend.add(r);details.append(suspend)
        self.sleep=group('Sleep history','Approximate duration and percentage change between the samples around suspend. Unplugged endpoints do not prove the charger stayed disconnected throughout.');details.append(self.sleep);self.sleep_rows=[]
        self.state_group=group('Power state','Latest recorded state, not a claim of active charging protocol.')
        self.state_labels={};self.state_rows={}
        for key,title in [('flow','Battery flow'),('bypass','Bypass request'),('cooling','CPU cooling state'),('cap','CPU frequency cap'),('thermal','Thermal inhibit'),('stamp','Last policy sample')]:
            r,l=action(title,value='Not recorded');self.state_group.add(r);self.state_labels[key]=l;self.state_rows[key]=r
        details.append(self.state_group)
        self.timeline=group('Power state changes','Observed changes between telemetry samples.');details.append(self.timeline);self.timeline_rows=[]
        self.wakes=group('Wake sources','Recorded kernel wake events; not per-app energy or guaranteed system resumes.');details.append(self.wakes)
        self.wake_rows=[]
        self.events=group('Charging and suspend log events','Event counts from the sampled kernel journal. Not every event is an error.');details.append(self.events);self.event_rows=[]
        self.protection_box=protection;self.protection_built=False;self.protection_live=None
        self.connect('close-request',self.on_close)
        Adw.StyleManager.get_default().connect('notify::dark',self.theme_changed)
        nav.select_row(nav.get_row_at_index(0));self.select_page(nav,nav.get_row_at_index(0));self.refresh(force=True);self.timer_id=GLib.timeout_add_seconds(self.refresh_interval,self.refresh)
        if smoke:
            self.smoke_deadline=time.monotonic()+8
            GLib.timeout_add_seconds(2,self.begin_smoke,app)
    def build_protection_page(self):
        if self.protection_built:return
        self.protection_built=True;protection=self.protection_box
        # Protection page: native preference rows, no active writes.
        self.livegroup=group('Current charging policy','Live and configured values are shown separately.')
        self.param_labels={};self.param_rows={}
        for key,title,sub in [
            ('cap','Charge limit','Configured / current kernel limit'),('rate','Fixed PD current','PPS ceiling shown separately'),('buck','PPS target & buck ICL',None),
            ('voltage','Pack voltage & temperature limits',None),('bypass','Bypass & watchdog',None),('service','Settings service',None)]:
            r,l=action(title,sub,'—');self.livegroup.add(r);self.param_labels[key]=l;self.param_rows[key]=r
        protection.append(self.livegroup)
        pg=group('Charge settings','Only supported kernel controls are shown. Administrator approval is requested when required.')
        self.cap=Gtk.SpinButton.new_with_range(50,90,1);self.cap.set_value(UPSTREAM_DEFAULTS[0])
        self.rate_values=[500,1000,1500,2000,2500,3000]
        self.rate=Gtk.DropDown.new_from_strings([f'{value/1000:g} A' for value in self.rate_values]);self.rate.set_selected(self.rate_values.index(UPSTREAM_DEFAULTS[1]))
        self.charge_busy=False;self.charge_info={};self.charge_dirty=False;self.charge_syncing=False
        self.cap_row=Adw.ActionRow(title='Maximum battery (%)',subtitle='Limit charge to preserve battery life')
        self.rate_row=Adw.ActionRow(title='Fixed PD max rate',subtitle='Effective at the next PD negotiation')
        for row,control in [(self.cap_row,self.cap),(self.rate_row,self.rate)]:
            control.set_valign(Gtk.Align.CENTER);row.add_suffix(control);pg.add(row)
        self.delta=Gtk.SpinButton.new_with_range(1,5,1);self.delta.set_value(2)
        self.manual_bypass=Gtk.Switch();self.delta.set_valign(Gtk.Align.CENTER);self.manual_bypass.set_valign(Gtk.Align.CENTER)
        self.delta_row=Adw.ActionRow(title="Resume hysteresis (%)")
        self.delta_row.set_tooltip_text("Resume charging this many percentage points below the configured limit.")
        self.delta_row.add_suffix(self.delta);pg.add(self.delta_row)
        self.bypass_row=Adw.ActionRow(title="Manual bypass")
        self.bypass_row.set_tooltip_text("Requests pack charging inhibit, not high input power. Kernel retains temperature and low-battery protection.")
        self.bypass_row.add_suffix(self.manual_bypass);pg.add(self.bypass_row)
        self.delta_row.set_visible(False);self.bypass_row.set_visible(False)
        self.cap.connect('value-changed',self.charge_edited);self.rate.connect('notify::selected',self.charge_edited)
        self.delta.connect("value-changed",self.charge_edited);self.manual_bypass.connect("notify::active",self.charge_edited)
        protection.append(pg);self.settings_group=pg
        buttons=Gtk.Box(spacing=8);buttons.set_halign(Gtk.Align.START)
        b=Gtk.Button(label='Apply');b.add_css_class('suggested-action');b.connect('clicked',self.apply_charge);buttons.append(b);self.preview_button=b
        self.reset_button=Gtk.Button(label='Reset defaults');self.reset_button.set_tooltip_text('TheMojoMan: 80% / 2000 mA. Apply to confirm.');self.reset_button.connect('clicked',self.reset_charge);buttons.append(self.reset_button)
        self.charge_buttons=buttons;protection.append(buttons)
        self.charge_notice=label('Checking kernel capabilities…','dim-label',True);protection.append(self.charge_notice)
        self.config=label('','dim-label',True);protection.append(self.config)
        self.alarm_group=group('Temperature alarms','Desktop warnings only. Checked once per telemetry sample while awake, without changing kernel protection.')
        alarm=load_alarm();self.alarm_settings=alarm;self.alarm_test_busy=False;self.alarm_enable=Gtk.Switch(active=alarm['enabled']);self.alarm_enable.set_valign(Gtk.Align.CENTER)
        enable_row=Adw.ActionRow(title='Temperature notifications');enable_row.add_suffix(self.alarm_enable);self.alarm_group.add(enable_row)
        self.alarm_low=Gtk.SpinButton.new_with_range(-5,15,1);self.alarm_low.set_value(alarm['low'])
        self.alarm_high=Gtk.SpinButton.new_with_range(35,45,1);self.alarm_high.set_value(alarm['high'])
        for title,widget in [('Low temperature (°C)',self.alarm_low),('High temperature (°C)',self.alarm_high)]:
            row=Adw.ActionRow(title=title);widget.set_valign(Gtk.Align.CENTER);row.add_suffix(widget);self.alarm_group.add(row)
        alarm_buttons=Gtk.Box(spacing=8);alarm_buttons.set_halign(Gtk.Align.START)
        save_button=Gtk.Button(label='Save alarms');save_button.add_css_class('suggested-action');save_button.connect('clicked',self.save_alarms);alarm_buttons.append(save_button)
        for kind in ('low','high'):
            test=Gtk.Button(label='Test '+kind);test.connect('clicked',self.test_alarm,kind);alarm_buttons.append(test)
        self.alarm_buttons=alarm_buttons;self.alarm_notice=label('','dim-label',True)
        protection.append(self.alarm_group);protection.append(alarm_buttons);protection.append(self.alarm_notice)
    def begin_smoke(self,app):
        self.nav.select_row(self.nav_rows['apps']);self.nav_rows['apps'].grab_focus();self.select_page(self.nav,self.nav_rows['apps'])
        GLib.timeout_add_seconds(1,self.finish_smoke,app);return False
    def finish_smoke(self,app):
        active=[key for key,row in self.nav_rows.items() if row.has_css_class('active-tab')]
        if self.stack.get_visible_child_name()!='apps' or active!=['apps'] or self.apps_list.get_row_at_index(1) is None:
            if time.monotonic()<self.smoke_deadline:
                if self.stack.get_visible_child_name()!='apps':
                    self.nav.select_row(self.nav_rows['apps']);self.nav_rows['apps'].grab_focus();self.select_page(self.nav,self.nav_rows['apps'])
                return True
            print('Apps view smoke assertion failed',file=sys.stderr);app.smoke_failed=True;app.quit();return False
        if 'remaining' not in self.runtime_label.get_text():
            print('Runtime estimate smoke assertion failed',file=sys.stderr);app.smoke_failed=True;app.quit();return False
        # Inactive help stays unallocated; active help creates its popover on demand.
        if not isinstance(self.sleep.get_header_suffix(),Gtk.MenuButton) or self.sleep.get_header_suffix().get_popover() is not None:
            print('Lazy info allocation assertion failed',file=sys.stderr);app.smoke_failed=True;app.quit();return False
        self.apps_help.popup()
        if self.apps_help.get_popover() is None:
            print('Touch info popover assertion failed',file=sys.stderr);app.smoke_failed=True;app.quit();return False
        self.apps_help.popdown()
        # Render a compact texture directly and check the Cairo → GDK path.
        graph=Plot('pct',(0,100),'%',(.2,.75,.49),compact=True)
        graph.update({'rows':[{'ts':1,'battery':{'pct':74,'online':0}}],'start':0,'end':2})
        if not isinstance(graph.get_paintable(),Gdk.MemoryTexture):
            print('Direct plot texture assertion failed',file=sys.stderr);app.smoke_failed=True;app.quit();return False
        graph.release()
        # Test what is actually painted, not just the selection flag. Simulate
        # the non-selected row retaining pointer hover after a touch.
        inactive=self.nav_rows['activity'];active_row=self.nav_rows['apps']
        inactive.set_state_flags(Gtk.StateFlags.PRELIGHT | Gtk.StateFlags.FOCUSED,False)
        def painted_alpha(row):
            snap=Gtk.Snapshot.new()
            snap.render_background(row.get_style_context(),0,0,64,64)
            node=snap.to_node()
            if node is None:return 0
            texture=self.get_renderer().render_texture(node,None)
            img=cairo.ImageSurface.create_from_png(io.BytesIO(texture.save_to_png_bytes().get_data()))
            img.flush()
            return int(img.get_data()[32*img.get_stride()+32*4+3]) if img.get_format()==cairo.FORMAT_ARGB32 else 255
        try:
            inactive_alpha=painted_alpha(inactive);active_alpha=painted_alpha(active_row)
            print(f'Row hover CSS test: inactive alpha={inactive_alpha}; active alpha={active_alpha}')
            if inactive_alpha!=0 or active_alpha==0:
                print('Sidebar background rendering assertion failed',file=sys.stderr);app.smoke_failed=True;app.quit();return False
        except (TypeError,AttributeError,GLib.Error,IndexError) as exc:
            print('Sidebar pixel smoke unavailable: '+str(exc),file=sys.stderr);app.smoke_failed=True;app.quit();return False
        inactive.unset_state_flags(Gtk.StateFlags.PRELIGHT | Gtk.StateFlags.FOCUSED)
        print('Apps view smoke: two rows rendered; exactly one matching active tab; touch info popover present')
        app.quit();return False
    def select_page(self,_,row):
        if not row:return
        previous=self.stack.get_visible_child_name()
        if row.key=='protection' and not self.protection_built:
            self.build_protection_page()
            if self.protection_live:self.update_protection_widgets(*self.protection_live)
        self.stack.set_visible_child_name(row.key)
        if previous!=row.key:
            if previous=='overview' and hasattr(self,'chart'):
                for graph in (self.chart,self.temp_chart,self.power_chart):graph.release()
            if previous=='activity':
                for group,rows in ((self.wakes,self.wake_rows),(self.events,self.event_rows),(self.sleep,self.sleep_rows),(self.timeline,self.timeline_rows)):
                    for old_row in rows:group.remove(old_row)
                    rows.clear()
            if previous=='apps' and hasattr(self,'apps_list'):
                self.apps_list.remove_all();self.apps_key=None;self.apps_signature=None;self.apps_icons.clear()

        for key,nav_row in self.nav_rows.items():
            if key==row.key:nav_row.add_css_class('active-tab')
            else:nav_row.remove_css_class('active-tab')
        self.title.set_title({'overview':'Battery','activity':'Activity','apps':'Apps','protection':'Protection'}[row.key])
        if row.key=='apps':self.refresh_apps(force=True)
        elif self.timer_id is not None:self.refresh(force=True)
        self.split.set_show_content(True)
    def build_apps_page(self,page):
        app_heading=heading_info('App usage','CPU share is measured CPU time divided by total tracked app CPU time, not battery percentage. Duration is CPU time, not screen time. GPU, display energy and untracked apps are excluded. On battery uses only intervals with unplugged endpoints.','title-2');page.append(app_heading);self.apps_help=app_heading.get_last_child()
        self.day_strip=Gtk.Box(spacing=4,homogeneous=True);self.day_strip.add_css_class('linked')
        self.day_buttons=[]
        page.append(self.day_strip)
        self.rebuild_days()
        self.apps_mode=Gtk.DropDown.new_from_strings(['All activity','On battery'])
        self.apps_mode.connect('notify::selected',lambda *_:self.refresh_apps(force=True))
        toolbar=Gtk.Box(spacing=12);self.apps_date=label('Today','heading');self.apps_date.set_hexpand(True)
        toolbar.append(self.apps_date);toolbar.append(self.apps_mode);page.append(toolbar)
        self.apps_coverage=label('Waiting for recorded app activity…','dim-label',True);page.append(self.apps_coverage)
        columns=Gtk.Box(spacing=8);left=label('Application','caption');left.set_hexpand(True);columns.append(left);columns.append(label('CPU share','caption'));page.append(columns)
        self.apps_list=Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.apps_list.add_css_class('boxed-list');page.append(self.apps_list)

    def rebuild_days(self):
        today=datetime.date.today();self.day_strip_date=today
        for btn in self.day_buttons:self.day_strip.remove(btn)
        self.day_buttons=[]
        for offset in range(6,-1,-1):
            day=today-datetime.timedelta(days=offset)
            btn=Gtk.ToggleButton(label=day.strftime('%d'));btn.set_tooltip_text(day.strftime('%A, %d %B %Y'))
            if self.day_buttons:btn.set_group(self.day_buttons[0])
            btn.set_active(day==self.app_day)
            btn.connect('toggled',self.day_selected,day)
            self.day_strip.append(btn);self.day_buttons.append(btn)
    def day_selected(self,btn,day):
        if btn.get_active():
            self.app_day=day
            if hasattr(self,'apps_mode'):self.refresh_apps(force=True)
    def display_app(self,raw):
        if raw in self.apps_icons:return self.apps_icons[raw]
        name=re.sub(r'\\x([0-9a-fA-F]{2})',lambda m:chr(int(m[1],16)),raw)
        try:info=DesktopAppInfo.new(name+'.desktop')
        except (TypeError,GLib.Error):info=None
        if info:
            result=(info.get_display_name() or name,info.get_icon())
        else:
            result=(name,Gio.ThemedIcon.new('application-x-executable-symbolic'))
        if len(self.apps_icons)<64:self.apps_icons[raw]=result
        return result
    def refresh_apps(self,force=False):
        if self.closed or self.stack.get_visible_child_name()!='apps':return
        today=datetime.date.today()
        if today!=self.day_strip_date:
            if self.app_day==self.day_strip_date:self.app_day=today
            self.rebuild_days()
        key=(self.app_day,self.apps_mode.get_selected()==1)
        if not force and key==self.apps_key and (self.app_day!=today or time.monotonic()-self.apps_updated<60):return
        if self.apps_busy:self.apps_pending=True;return
        self.apps_busy=True
        def worker():
            try:
                if self.smoke:
                    result={'day':key[0],'coverage':3600,'total_cpu':100,'apps':[{'name':'org.mozilla.Firefox','cpu_seconds':70,'share':70},{'name':'org.gnome.TextEditor','cpu_seconds':30,'share':30}]}
                else:result=daily_app_usage(DEFAULT,key[0],on_battery=key[1])
                GLib.idle_add(self.render_apps,key,result,None)
            except Exception as exc:GLib.idle_add(self.render_apps,key,None,str(exc))
        threading.Thread(target=worker,daemon=True).start()
    def render_apps(self,key,result,error):
        self.apps_busy=False
        pending=self.apps_pending;self.apps_pending=False
        if self.closed or self.stack.get_visible_child_name()!='apps':return False
        if key!=(self.app_day,self.apps_mode.get_selected()==1):
            self.refresh_apps(force=True);return False
        if error:self.apps_coverage.set_text('Unable to read app usage: '+error);return False
        self.apps_key=key;self.apps_updated=time.monotonic()
        today=datetime.date.today()
        self.apps_date.set_text(('Today, ' if key[0]==today else '')+key[0].strftime('%d %B %Y'))
        def duration(sec):
            if sec<60:return f'{sec:.1f} s'
            if sec<3600:return f'{sec/60:.1f} min'
            return f'{sec/3600:.1f} h'
        rows=result['apps']
        self.apps_coverage.set_text(f"{len(rows)} apps · {duration(result['total_cpu'])} CPU time" if result['coverage'] else 'No comparable samples yet.')
        self.apps_coverage.set_tooltip_text(f"{duration(result['coverage'])} of sampled intervals. CPU time can exceed wall time on multiple cores.")
        signature=(key,len(rows),tuple((a['name'],a['cpu_seconds'],a['share']) for a in rows[:64]))
        if signature==self.apps_signature:
            if pending:self.refresh_apps(force=True)
            return False
        self.apps_signature=signature;self.apps_list.remove_all()
        for app in rows[:64]:
            title,gicon=self.display_app(app['name'])
            r=Adw.ActionRow(title=GLib.markup_escape_text(title),subtitle=f"{duration(app['cpu_seconds'])} CPU time")
            img=Gtk.Image.new_from_gicon(gicon or Gio.ThemedIcon.new('application-x-executable-symbolic'));img.set_pixel_size(36);r.add_prefix(img)
            v=label(f"{app['share']:.1f}%","numeric");v.set_valign(Gtk.Align.CENTER);r.add_suffix(v)
            self.apps_list.append(r)
        if not rows:
            self.apps_list.append(Adw.ActionRow(title='No app activity recorded',subtitle='Select another day or allow two samples to accumulate.'))
        if len(rows)>64:self.apps_list.append(Adw.ActionRow(title=f'{len(rows)-64} more apps not shown'))
        if pending:self.refresh_apps(force=True)
        return False
    def page(self,key,title):
        scroll=Gtk.ScrolledWindow();scroll.set_policy(Gtk.PolicyType.NEVER,Gtk.PolicyType.AUTOMATIC)
        clamp=Adw.Clamp(maximum_size=880,tightening_threshold=600)
        box=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=18)
        for m in ('top','bottom','start','end'):getattr(box,'set_margin_'+m)(24)
        clamp.set_child(box);scroll.set_child(clamp);self.stack.add_named(scroll,key);return box
    def theme_changed(self,*_):
        if self.stack.get_visible_child_name()=='overview':
            for graph in (self.chart,self.temp_chart,self.power_chart):graph.update(graph.data)
    def set_refresh(self,index):
        self.refresh_interval=(2,5,10,30)[index]
        if self.timer_id: GLib.source_remove(self.timer_id)
        self.timer_id=GLib.timeout_add_seconds(self.refresh_interval,self.refresh)
        if not self.smoke:
            try:
                self.pref_path.parent.mkdir(parents=True,exist_ok=True)
                tmp=self.pref_path.with_suffix('.tmp')
                tmp.write_text(json.dumps({'refresh_seconds':self.refresh_interval}))
                tmp.replace(self.pref_path)
            except OSError: pass
        self.refresh()
    def on_close(self,*_):
        self.closed=True
        if self.timer_id:GLib.source_remove(self.timer_id);self.timer_id=None
        return False
    def range_changed(self,index):
        hours=(1,6,24)[index]
        if hours==self.hours:return
        self.hours=hours
        self.range_sel.set_selected(index);self.act_range.set_selected(index)
        self.refresh(force=True)
    def save_alarms(self,*_):
        if self.smoke:return
        try:
            config={'enabled':self.alarm_enable.get_active(),'low':self.alarm_low.get_value_as_int(),'high':self.alarm_high.get_value_as_int()}
            save_alarm(config);self.alarm_settings=config
            self.alarm_notice.set_text('Alarms saved.')
        except (OSError,ValueError) as e:self.alarm_notice.set_text(str(e))
    def test_alarm(self,_button,kind):
        if self.smoke or self.alarm_test_busy:return
        self.alarm_test_busy=True
        threshold=(self.alarm_low if kind=='low' else self.alarm_high).get_value_as_int()
        def worker():
            try:notify_alarm(kind,threshold,threshold,True);msg='Test sent.'
            except Exception as e:msg=str(e)
            GLib.idle_add(self.alarm_test_finished,msg)
        threading.Thread(target=worker,daemon=True).start()
    def alarm_test_finished(self,msg):
        self.alarm_test_busy=False
        if not self.closed:self.alarm_notice.set_text(msg)
        return False
    def charge_edited(self,*_):
        if not self.charge_syncing:
            self.charge_dirty=True;self.config.set_text('')
    def reset_charge(self,*_):
        if self.charge_busy or self.charge_info.get('kind') not in ('erhai','unified','unified_v2'):return
        self.cap.set_value(UPSTREAM_DEFAULTS[0]);self.set_rate_value(UPSTREAM_DEFAULTS[1]);self.delta.set_value(2);self.manual_bypass.set_active(False)
        self.charge_dirty=True;self.config.set_text('Defaults selected. Press Apply.')
    def apply_charge(self,*_):
        if self.charge_busy or not self.charge_info.get('available') or self.smoke:return
        self.charge_busy=True;self.preview_button.set_sensitive(False);self.reset_button.set_sensitive(False)
        self.cap.set_sensitive(False);self.rate.set_sensitive(False);self.delta.set_sensitive(False);self.manual_bypass.set_sensitive(False)
        self.config.set_text('Waiting for administrator approval…' if self.charge_info.get('auth') else 'Applying kernel settings…')
        cap=self.cap.get_value_as_int();rate=self.rate_values[self.rate.get_selected()];info=dict(self.charge_info)
        delta=self.delta.get_value_as_int();manual=bool(self.manual_bypass.get_active())
        def worker():
            try:result=apply_local(cap,rate,info,delta=delta,manual=manual);GLib.idle_add(self.charge_applied,result,True)
            except Exception as e:GLib.idle_add(self.charge_applied,str(e),False)
        threading.Thread(target=worker,daemon=True).start()
    def charge_applied(self,message,success):
        self.charge_busy=False
        if self.closed:return False
        self.config.set_text(message)
        if success:self.charge_dirty=False
        self.refresh(force=True);return False
    def set_rate_value(self,value):
        if value not in self.rate_values:
            self.rate_values=sorted(set(self.rate_values+[value]))
            self.rate.set_model(Gtk.StringList.new([f'{v/1000:g} A' for v in self.rate_values]))
        self.rate.set_selected(self.rate_values.index(value))
    def update_charge_controls(self,s):
        info=s.get('charge_control',{});self.charge_info=info
        kind=info.get('kind','none');vendor=kind in ('erhai','unified','unified_v2');supported=kind!='none'
        self.settings_group.set_visible(supported);self.charge_buttons.set_visible(supported)
        self.charge_notice.set_visible(supported or s.get('erhai',False));self.config.set_visible(supported)
        self.rate_row.set_visible(vendor);self.reset_button.set_visible(vendor)
        v2=kind=="unified_v2";self.delta_row.set_visible(v2);self.bypass_row.set_visible(v2)
        self.delta.set_sensitive(not self.charge_busy and bool(info.get("available")));self.manual_bypass.set_sensitive(not self.charge_busy and bool(info.get("available")))
        self.preview_button.set_sensitive(bool(info.get('available')) and not self.charge_busy)
        self.reset_button.set_sensitive(not self.charge_busy)
        self.cap.set_sensitive(not self.charge_busy);self.rate.set_sensitive(not self.charge_busy)
        persistence='Saved through the existing boot service.' if info.get('persist') else 'Runtime setting; persistence depends on the system.'
        reason=info.get('reason') or 'Charging controls unavailable.'
        self.charge_notice.set_tooltip_text((reason+' '+persistence) if supported else reason)
        self.charge_notice.set_text(('Admin approval required' if info.get('auth') else 'Ready to apply') if info.get('available') else reason)
        if not self.charge_dirty and not self.charge_busy:
            self.charge_syncing=True
            try:
                if info.get('cap') is not None:self.cap.set_value(max(50,min(90,info['cap'])))
                if vendor and info.get('rate') is not None and 500<=info['rate']<=3000:self.set_rate_value(info['rate'])
                if v2 and info.get("delta") is not None:self.delta.set_value(info["delta"])
                if v2:self.manual_bypass.set_active(bool(info.get("manual")))
            finally:self.charge_syncing=False
    def refresh(self,force=False):
        if self.closed:return False
        if self.stack.get_visible_child_name()=='apps':
            self.refresh_apps(force=force)
            return True
        if self.busy:return True
        self.busy=True;hours=self.hours;overview_visible=self.stack.get_visible_child_name()=='overview'
        need_history=force or self.history_cache is None or self.history_hours!=hours or time.monotonic()-self.history_updated>=30
        cache=self.history_cache
        def worker():
            try:
                b,g,s,d=mock() if self.smoke else (*live(),history(DEFAULT,hours,include_app_impact=False) if need_history else cache)
                if need_history and not self.smoke:d['fastcharge_obs']=last_fastcharge_observation() if b.get('capabilities',{}).get('erhai') else None
                if not self.smoke and b.get('online')!=0:
                    self.upower_cache=None;self.upower_updated=0;self.upower_battery=None
                elif not self.smoke and overview_visible and b.get('battery_count')==1:
                    stamp=time.monotonic();battery=b.get('battery_name')
                    if force or battery!=self.upower_battery or stamp-self.upower_updated>=10:
                        self.upower_cache=upower_display_properties();self.upower_updated=stamp;self.upower_battery=battery
                    b['system_runtime']=self.upower_cache
                GLib.idle_add(self.update,b,g,s,d,hours,need_history)
            except Exception as e: GLib.idle_add(self.fail,str(e))
        threading.Thread(target=worker,daemon=True).start()
        return True
    def fail(self,msg):self.busy=False;self.status.set_text('Unable to read data: '+msg);return False
    def update_capabilities(self,b,s):
        c=b.get('capabilities')
        if not c:return # mock or legacy UI sample
        native_erhai=c.get('erhai',False)
        self.metric_cards['temp'].set_visible(c.get('temperature',False))
        self.metric_cards['w'].set_visible(c.get('power',False))
        self.temp_history_card.set_visible(c.get('temperature',False))
        self.chart.compact=c.get('temperature',False)
        self.power_history_card.set_visible(c.get('power',False))
        self.protocol.set_visible(c.get('protocol',False))
        for k,r in self.health_rows.items():r.set_visible(c.get(k,False))
        self.health_group.set_visible(any(c.get(k,False) for k in self.health_rows))
        self.wakes.set_visible(c.get('wakeup',False) or bool(self.history_cache and self.history_cache.get('wakes')))
        self.suspend_group.set_visible(c.get('suspend_stats',False))
        self.state_rows['cooling'].set_visible(c.get('cpu_cooling',False))
        self.state_rows['cap'].set_visible(c.get('cpu_caps',False))
        show_protection=native_erhai or c.get('charge_limit',False) or c.get('temperature',False)
        if not show_protection and self.stack.get_visible_child_name()=='protection':
            self.nav.select_row(self.nav_rows['overview'])
        self.nav_rows['protection'].set_visible(show_protection)
        self.protection_live=(c,s)
        if self.protection_built:self.update_protection_widgets(c,s)
        self.state_rows['bypass'].set_visible(native_erhai)
        self.state_rows['thermal'].set_visible(native_erhai and s.get('thermal_inhibit') is not None)
    def update_protection_widgets(self,c,s):
        native_erhai=c.get('erhai',False)
        for k,r in self.param_rows.items():r.set_visible(native_erhai or k=='cap' and c.get('charge_limit',False))
        self.update_charge_controls(s)
        for widget in (self.alarm_group,self.alarm_buttons,self.alarm_notice):widget.set_visible(c.get('temperature',False))
    def update(self,b,g,s,d,hours,history_changed):
        self.busy=False
        if self.closed:return False
        if hours!=self.hours:self.refresh(force=True);return False
        if history_changed:self.history_cache=d;self.history_updated=time.monotonic();self.history_hours=hours
        self.update_capabilities(b,s)
        pct=b.get('pct');self.pct.set_text(fmt(pct,'%',0));self.progress.set_fraction(min(1,max(0,(pct or 0)/100)))
        self.cards['temp'].set_text(fmt(b.get('temp_c'),' °C'));self.cards['w'].set_text(fmt(b.get('w'),' W'))
        self.pill.set_text('Plugged in' if b.get('online')==1 else 'On battery' if b.get('online')==0 else 'Unknown')
        estimate=preferred_runtime(b,d.get('runtime_discharge'),b.get('system_runtime'))
        if estimate is not None:
            estimate_hours=estimate['hours'];system=estimate.get('kind')=='upower'
            minutes=int(estimate['seconds_to_empty']/60+.5) if system else max(0,int(round(estimate_hours*4))*15)
            remaining='>48 h' if estimate_hours>48 else '<1 min' if system and minutes==0 else '<15 min' if minutes==0 else (f'{minutes//60} h {minutes%60:02d} min' if minutes>=60 else f'{minutes} min')
            self.runtime_label.set_text('~ '+remaining+' remaining')
            self.runtime_label.set_tooltip_text('UPower system estimate (same source as GNOME). Actual runtime changes with workload.' if system else
                f"Fallback estimate from {estimate['source']} and {estimate['seconds']/60:.0f} min of recent discharge "
                f"({estimate['rate']:.1f} {estimate['unit']}). Actual runtime changes with workload.")
        else:
            self.runtime_label.set_text('Calculating…')
            self.runtime_label.set_tooltip_text('Needs at least 3 minutes of valid recent unplugged discharge and readable battery capacity.')
        self.runtime_label.set_visible(b.get('online')==0 and b.get('pct') is not None)

        self.status.set_text(f"{b.get('status') or ('No system battery detected' if not b.get('capabilities',{}).get('battery',True) else 'Unknown')}   ·   Pack {fmt(b.get('v'),' V',2)}   ·   Battery current {fmt(b.get('a'),' A',2)}")
        proto=b.get('usb_protocol',{}); reported=proto.get('type','Not reported')
        obs=d.get('fastcharge_obs')
        if b.get('online')==1 and obs:
            rated=obs.get('request_a')
            request=f" · Last request {rated:.1f} A (adapter side)" if rated is not None else ''
            self.protocol.set_text(obs['name']+" · last observed")
            self.protocol.set_tooltip_text("Driver last seen "+datetime.datetime.fromtimestamp(obs['ts']).strftime('%H:%M')+request+" · USB reported: "+reported)
        elif b.get('online')!=0:
            self.protocol.set_text(reported)
            self.protocol.set_tooltip_text('Driver-reported USB type; fast-charge mode not verified.')
        else:self.protocol.set_text('');self.protocol.set_tooltip_text(None)
        self.protocol.set_visible(b.get('online')!=0 and b.get('capabilities',{}).get('protocol',True))
        self.sidebar_values['overview'].set_text(fmt(pct,'%',0)+('  •  '+fmt(b.get('temp_c'),'°C') if b.get('temp_c') is not None else ''))
        self.sidebar_values['activity'].set_text(f"{sum(n for _,n in d['wakes']):.0f} wakeups")
        self.sidebar_values['protection'].set_text('Limit '+fmt(s.get('wanted_cap'),'%',0))
        self.guard_banner.set_revealed(bool(g));self.guard_banner.set_visible(bool(g));
        if g:self.guard_banner.set_title('Additional thermal observer: '+f"{g.get('event','unknown')} ({g.get('mode','unknown')})")
        temp=b.get('temp_c')
        danger=(g.get('event') in ('hot-trip','cold-trip','sensor-error')) or (temp is not None and (temp>=42 or temp<=5))
        self.danger_box.set_visible(danger)
        if danger:
            why='Battery too hot' if temp is not None and temp>=42 else 'Battery too cold' if temp is not None and temp<=5 else 'Battery temperature unavailable'
            self.danger_label.set_text('DANGER — '+why+'. Disconnect the charger if charging protection is not confirmed.')
        if history_changed and self.stack.get_visible_child_name()=='overview':
            for graph in (self.chart,self.temp_chart,self.power_chart):graph.update(d)
        self.history_note.set_text(f"{len(d['rows'])} samples")
        self.energy_in.set_text(f"{d['charge_wh']:.2f} Wh" if d['covered_hours']>0 else '—');self.energy_out.set_text(f"{d['discharge_wh']:.2f} Wh" if d['covered_hours']>0 else '—')
        self.coverage.set_text(f"{d['covered_hours']:.2f} h sampled · estimated")
        self.suspend_ok.set_text(fmt(d.get('suspend_ok'),'',0));self.suspend_fail.set_text(fmt(d.get('suspend_fail'),'',0))
        if history_changed and self.stack.get_visible_child_name()=='activity':
            for r in self.wake_rows:self.wakes.remove(r)
            self.wake_rows=[]
            for name,count in d['wakes'] or [('No wakeup history',0)]:
                display,raw=wake_display(name);r,_=action(display,raw if raw!=display else None,value=str(int(count)) if count else '—')
                self.wakes.add(r);self.wake_rows.append(r)
            for r in self.event_rows:self.events.remove(r)
            self.event_rows=[]
            for name,count in d['events'] or [('No recorded events',0)]:
                titles={'pps':'PPS messages','vooc':'VOOC messages','feed_drop':'Charge pump feed drops','pack_stall':'Pack stall events','charge_collapse':'Input voltage collapse','charge_timeout':'Charging timeouts','suspend_entry':'Suspend entries','suspend_exit':'Suspend exits','suspend_inhibitor':'Suspend inhibitors'}
                r,_=action(titles.get(name,name.replace('_',' ').capitalize()),value=str(count) if count else '—');self.events.add(r);self.event_rows.append(r)
            # Sleep duration comes from boottime versus monotonic, not timer gaps.
            for row in self.sleep_rows:self.sleep.remove(row)
            self.sleep_rows=[]
            for sleep in reversed(d.get('sleep_sessions',[])):
                mins=int(sleep['seconds']/60); duration=f'{mins//60} h {mins%60} m' if mins>=60 else f'{mins} min' if mins else f"{sleep['seconds']:.0f} sec"
                before,after=sleep['before'],sleep['after']
                subtitle=datetime.datetime.fromtimestamp(sleep['end']).strftime('%d %b %H:%M')+' · '+fmt(before,'%',0)+' → '+fmt(after,'%',0)
                if sleep['loss_pct'] is None:value='Not comparable'
                elif sleep['loss_per_hour'] is None:value=f"{sleep['loss_pct']:.0f}% drop"
                else:value=f"{sleep['loss_pct']:.0f}% · {sleep['loss_per_hour']:.2f}%/h"
                row,_=action(duration,subtitle,value);self.sleep.add(row);self.sleep_rows.append(row)
            if not self.sleep_rows:
                row,_=action('No recorded suspend sessions',value='—');self.sleep.add(row);self.sleep_rows.append(row)
            pol=d.get('latest_policy') or {}
            flow={'unplugged':'On battery','net_discharging':'Net discharge while plugged','low_net_charging':'Low net charge','net_charging':'Net charging','near_zero':'Near-zero net flow','unknown':'Unknown'}
            cooling=[x for x in pol.get('cooling_devices',[]) if 'cpufreq' in str(x.get('type','')).lower()]
            active=[x for x in cooling if isinstance(x.get('cur_state'),(int,float)) and x['cur_state']>0]
            caps=[x for x in pol.get('cpu_policies',[]) if x.get('cap_active') is True]
            values={'flow':flow.get(pol.get('net_flow_state'),'Not recorded'),
                    'bypass':'On' if pol.get('bypass_requested') is True else 'Off' if pol.get('bypass_requested') is False else 'Not recorded',
                    'cooling':f"{len(active)} cooling device(s) active" if active else 'No active CPU cooling' if cooling else 'Not recorded',
                    'cap':f"{len(caps)} policy cap(s) active" if caps else 'No sampled cap' if pol.get('cpu_policies') else 'Not recorded',
                    'thermal':'Active' if pol.get('thermal_inhibit') is True else 'Inactive' if pol.get('thermal_inhibit') is False else 'Not exposed',
                    'stamp':datetime.datetime.fromtimestamp(d['policy_ts']).strftime('%H:%M:%S') if d.get('policy_ts') else 'Not recorded'}
            for key,val in values.items():self.state_labels[key].set_text(val)
            for row in self.timeline_rows:self.timeline.remove(row)
            self.timeline_rows=[]
            for event in reversed(d.get('policy_events',[])):
                f=event['field'];v=event['value']
                title={'bypass_requested':'Bypass request','net_flow_state':'Battery flow','thermal_inhibit':'Thermal inhibit','max_soc_live_pct':'Charge limit','cpu_policies':'CPU policy','cooling_devices':'Cooling state','ucsi_ports':'USB connection'}.get(f,f.replace('_',' ').capitalize())
                if isinstance(v,bool):val='On' if v else 'Off'
                elif isinstance(v,(dict,list)):val='State changed'
                else:val=str(v) if v is not None else 'Not reported'
                if f=='net_flow_state':val=flow.get(v,val)
                row,_=action(title,datetime.datetime.fromtimestamp(event['ts']).strftime('%H:%M:%S'),val);self.timeline.add(row);self.timeline_rows.append(row)
            if not self.timeline_rows:
                row,_=action('No recorded state changes',value='—');self.timeline.add(row);self.timeline_rows.append(row)
        self.health_fields['health_pct'].set_text(fmt(b.get('health_pct'),'%',1) + (' (estimated)' if b.get('health_source')=='full/design estimate' else '') if b.get('health_pct') is not None else 'Not reported')
        self.health_fields['cycle_count'].set_text(fmt(b.get('cycle_count'),'',0) if b.get('cycle_count') is not None else 'Not reported')
        self.health_fields['health_state'].set_text(b.get('health_state') or 'Not reported')
        if self.protection_built:
            parked=s.get('bypass') and s.get('cap')==100 and s.get('wanted_cap') is not None
            for k,value in {
                'cap':f"{fmt(s.get('wanted_cap'),'%',0)} / {fmt(s.get('cap'),'%',0)}"+(' (parked)' if parked else ''),
                'rate':f"{fmt(s.get('fixed_pd_a'),' A')} / PPS {fmt(s.get('pps_max_a'),' A')}",
                'buck':f"{fmt(s.get('pps_target_a'),' A')} / {fmt(s.get('buck_icl_a'),' A')}",
                'voltage':f"{fmt(s.get('max_v'),' V',2)} · {fmt(s.get('min_temp'),'°C',0)}–{fmt(s.get('max_temp'),'°C',0)}",
                'bypass':f"{'On' if s.get('bypass') else 'Off'} · {fmt(s.get('stall'),'',0)} polls",
                'service':'Existing service found' if s.get('service_present') else 'Not reported'
            }.items():self.param_labels[k].set_text(value)
        return False

class App(Adw.Application):
    def __init__(self,smoke):
        super().__init__(application_id='io.erhai.PowerManager.Smoke' if smoke else 'io.erhai.PowerManager');self.smoke=smoke;self.smoke_failed=False
    def do_activate(self):
        win=self.get_active_window()
        if not win:
            Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_LIGHT if self.smoke and os.environ.get('ERHAI_SMOKE_LIGHT')=='1' else Adw.ColorScheme.DEFAULT)
            css=Gtk.CssProvider()
            css.load_from_data(b"""
                .power-card { padding: 20px; border-radius: 18px; background: @card_bg_color; color: @card_fg_color; }
                .hero-card { border: 1px solid alpha(@accent_color,0.35); }
                
                .hero-value { font-size: 44px; font-weight: 800; }
                .metric-value { font-size: 28px; font-weight: 700; }
                .metric-heading { padding: 5px 0 6px 0; }
                .status-pill { padding: 7px 12px; border-radius: 20px; background: alpha(@success_color,0.14); color: @success_color; font-weight: 600; }
                .battery-progress trough, .battery-progress progress { min-height: 9px; border-radius: 8px; }
                .battery-progress progress { background: #33b982; }
                .numeric { font-weight: 600; }
                /* Native hover/focus remains after touchscreen release. Never draw a
                   second filled tab; keyboard focus can retain its outline. */
                .erhai-nav row.erhai-nav-row:not(.active-tab),
                .erhai-nav row.erhai-nav-row:not(.active-tab):hover,
                .erhai-nav row.erhai-nav-row:not(.active-tab):active,
                .erhai-nav row.erhai-nav-row:not(.active-tab):focus,
                .erhai-nav row.erhai-nav-row:not(.active-tab):selected {
                    background-color: transparent;
                    background-image: none;
                    box-shadow: none;
                    transition: none;
                }
                .erhai-nav row.erhai-nav-row.active-tab,
                .erhai-nav row.erhai-nav-row.active-tab:hover,
                .erhai-nav row.erhai-nav-row.active-tab:focus,
                .erhai-nav row.erhai-nav-row.active-tab:selected {
                    background-color: alpha(@accent_color,0.18);
                    background-image: none;
                    color: @window_fg_color;
                    border-radius: 10px;
                    transition: none;
                }
                .danger-banner { padding: 12px; border-radius: 12px; background: alpha(@error_color,0.16); color: @error_color; font-weight: 700; }
            """)
            Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(),css,Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            win=Window(self,self.smoke)
        win.present()
if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--smoke-test',action='store_true');ns=ap.parse_args();app=App(ns.smoke_test);rc=app.run([]);sys.exit(1 if app.smoke_failed else rc)
