"""Read-only native dashboard data; no hardware writes or subprocesses."""
import datetime as dt, json, math, re, time, sqlite3, subprocess
from collections import Counter, deque
from pathlib import Path
from contextlib import closing
import sys
if not (Path(__file__).resolve().parent/'battery_source.py').is_file():
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from battery_source import sample_battery
from charge_control import capability as charge_capability
DEFAULT = Path.home()/'.local/state/erhai-telemetry'

def read(p):
    try: return p.read_text().strip()
    except OSError: return None

def num(p,div=1):
    try:
        n=int(read(p))/div
        return n if math.isfinite(n) else None
    except (ValueError,TypeError): return None

def settings(root=Path('/')):
    sys=root/'sys/module'
    pps=sys/'erhai_pps/parameters'
    glink=sys/'erhai_otg_glink/parameters'
    state=read(root/'etc/default/erhai-charge') or ''
    unit=read(root/'etc/systemd/system/erhai-charging-limits.service') or ''
    saved=re.search(r'^ERHAI_MAX_SOC_SAVED=(\d+)$',state,re.M)
    bypass=re.search(r'^ERHAI_BYPASS_CHARGE=1$',state,re.M) is not None
    if num(glink/'charge_policy_version') in (2,3):
        value=read(glink/'manual_bypass');bypass=value in ('Y','1') if value in ('Y','N','0','1') else None
        saved=None
    def bootsetting(name):
        match=re.search(r'echo\s+(\d+)\s+>\s+/sys/module/[^;\s]+/parameters/'+re.escape(name)+r'(?:[;\s\x27]|$)',unit)
        return int(match.group(1)) if match else None
    cap=num(glink/'max_soc')
    boot_cap,boot_rate=bootsetting('max_soc'),bootsetting('pps_pd9v_icl_ma')
    if (glink/'thermal_inhibit').exists() and 'charge_limits.py apply' in unit:
        cfg=read(root/'etc/erhai/charging-limits.conf') or ''
        cm=re.search(r'^ERHAI_MAX_SOC=(\d+)$',cfg,re.M)
        rm=re.search(r'^ERHAI_PD9V_ICL_MA=(\d+)$',cfg,re.M)
        if cm and 50<=int(cm[1])<=90:boot_cap=int(cm[1])
        if rm and 500<=int(rm[1])<=3000 and int(rm[1])%100==0:boot_rate=int(rm[1])
    if num(glink/'charge_policy_version') in (2,3) and 'charge_policy_v2.py apply' in unit:
        cfg=read(root/'etc/erhai/charging-limits-v2.conf') or ''
        cm=re.search(r'^max_soc=(\d+)$',cfg,re.M);rm=re.search(r'^fixed_pd_ma=(\d+)$',cfg,re.M)
        if cm and 50<=int(cm[1])<=90:boot_cap=int(cm[1])
        if rm and 500<=int(rm[1])<=3000 and int(rm[1])%100==0:boot_rate=int(rm[1])
    wanted=int(saved.group(1)) if bypass and saved and cap==100 else boot_cap
    return {'cap':cap,'wanted_cap':wanted,'boot_cap':boot_cap,
            'fixed_pd_a':num(pps/'pps_pd9v_icl_ma',1000),'boot_fixed_pd_ma':boot_rate,
            'pps_max_a':num(pps/'pps_max_curr_ma',1000),'pps_target_a':num(pps/'pps_target_curr_ma',1000),
            'buck_icl_a':num(pps/'pps_iclim_ma',1000),'pps_stop_soc':num(pps/'pps_soc_stop'),
            'max_v':num(pps/'pps_vbat_max_mv',1000),'max_temp':num(pps/'pps_temp_max_c'),
            'min_temp':num(pps/'pps_temp_min_c'),'stall':num(pps/'pps_stall_polls'),
            'bypass':bypass,'thermal_inhibit':read(glink/'thermal_inhibit'),
            'service_present':bool(unit)}

def usb_report(root,online):
    """Expose driver-reported USB type, not an inference from current."""
    if online==0:return {'type':'Disconnected','pps_advertised':False}
    paths=sorted((root/'sys/class/power_supply').glob('ucsi-source-psy-*'))
    for p in paths:
        if num(p/'online')!=1:continue
        raw=read(p/'usb_type') or ''
        active=re.search(r'\[([^\]]+)\]',raw)
        if active:
            typ={'PD':'USB PD','PD_PPS':'USB PD PPS','C':'USB Type-C','SDP':'USB SDP','DCP':'USB DCP','CDP':'USB CDP'}.get(active[1],active[1])
            return {'type':typ,'pps_advertised':True if active[1]=='PD_PPS' else None}
    return {'type':'Not reported','pps_advertised':None}

def protocol_from_events(events):
    """Sort by journal timestamp: journalctl --grep -n may return newest first."""
    active=None
    for stamp,msg in sorted(events,key=lambda row:row[0]):
        if 'charger removed' in msg or 'exit: detach' in msg or 'partner_change role -> 0' in msg:
            active=None
        elif 'master CP enabled' in msg and 'fastchg delivering' in msg:
            m=re.search(r'curr code (\d+)',msg)
            active={'name':'SuperVOOC','ts':stamp,'request_a':int(m[1])/10 if m else None}
        elif 'PPS CP 2:1 ENGAGED' in msg or ('erhai_pps:' in msg and 'CP slave closing' in msg):
            active={'name':'PPS','ts':stamp,'request_a':None}
        elif active and active['name']=='SuperVOOC' and 'auto: step to curve' in msg:
            m=re.search(r'\(clamped (\d+)\)',msg)
            if m:active={'name':'SuperVOOC','ts':stamp,'request_a':int(m[1])/10}
        elif active and active['name']=='SuperVOOC' and any(k in msg for k in ('VOOC PHY stopped','auto fast-charge declined','fastchg stop:','fastchg thermal backstop','fastchg backstop tripped','fastchg_deliver disarmed','auto fast-charge finished')):
            active=None
        elif active and active['name']=='PPS' and any(k in msg for k in ('PPS CP: master disengaged','charging inhibited by policy','erhai_pps: exit:')):
            active=None
    return active

def last_fastcharge_observation():
    """Read bounded explicit current-boot driver events. Last observed, not guaranteed live."""
    pattern='partner_change role -> 0|PPS CP 2:1 ENGAGED|CP slave closing|PPS CP: master disengaged|charging inhibited by policy|erhai_pps: exit:|master CP enabled.*fastchg delivering|VOOC PHY stopped|charger removed|auto: step to curve|auto fast-charge declined|fastchg stop:|fastchg thermal backstop|fastchg backstop tripped|fastchg_deliver disarmed|auto fast-charge finished'
    try:
        result=subprocess.run(['journalctl','-k','-b','--no-pager','-o','json','--grep',pattern,'-n','60'],capture_output=True,text=True,timeout=3,check=False)
        if result.returncode:return None
        events=[]
        for line in result.stdout.splitlines():
            try:
                row=json.loads(line);msg=row.get('MESSAGE','');ts=int(row['__REALTIME_TIMESTAMP'])/1e6
                if isinstance(msg,str):events.append((ts,msg))
            except (TypeError,ValueError,KeyError):pass
        return protocol_from_events(events)
    except (OSError,subprocess.TimeoutExpired):return None

def wake_display(name):
    raw=name.split(':',1)[-1]
    x=raw.lower()
    if 'touch' in x or 'nvt' in x:return 'Touchscreen',name
    if 'pwrkey' in x or 'power-key' in x or 'powerkey' in x:return 'Power button',name
    if 'ucsi' in x or 'typec' in x:return 'USB-C controller',name
    if 'wlan' in x or 'wifi' in x or 'cnss' in x:return 'Wi-Fi',name
    if 'bluetooth' in x:return 'Bluetooth',name
    if 'thermal' in x:return 'Thermal sensor',name
    return raw,name

def live(root=Path('/')):
    b=sample_battery(root)
    try:
        guard=json.loads(read(root/'run/erhai-battery-guard/status.json') or '{}')
        if not 0<=time.time()-float(guard.get('ts',0))<=30: guard={}
    except (ValueError,TypeError): guard={}
    s=settings(root)
    s['erhai']=b['capabilities']['erhai']
    s['charge_control']=charge_capability(root)
    if not s['erhai']:
        s['cap']=b.get('charge_limit_pct');s['wanted_cap']=b.get('charge_limit_pct');s['bypass']=None
    return b,guard,s

def _history_rows(path, cutoff, now):
    """Stream ordered SQLite payloads; legacy JSONL keeps sorted dedup semantics."""
    db=path/"telemetry.sqlite3"
    if db.is_file():
        try:
            with closing(sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True,timeout=1)) as con:
                con.execute("PRAGMA cache_size=-512")
                for (payload,) in con.execute("SELECT payload FROM samples WHERE ts BETWEEN ? AND ? ORDER BY ts",(cutoff,now)):
                    try:
                        r=json.loads(payload)
                        if isinstance(r,dict) and isinstance(r.get("battery"),dict): yield r
                    except (ValueError,TypeError): pass
        except sqlite3.Error:
            raise RuntimeError("SQLite history temporarily unavailable; retrying")
        return
    seen=set(); rows=[]
    for f in sorted(path.glob("*.jsonl")):
        try:
            date=dt.date.fromisoformat(f.name[:10])
            if date<dt.datetime.fromtimestamp(cutoff,dt.timezone.utc).date(): continue
            with f.open() as fh:
                for line in fh:
                    try:
                        r=json.loads(line)
                        if cutoff<=float(r["ts"])<=now and isinstance(r.get("battery"),dict) and r["ts"] not in seen: rows.append(r);seen.add(r["ts"])
                    except (ValueError,TypeError,KeyError): pass
        except (OSError,ValueError): continue
    yield from sorted(rows,key=lambda x:x["ts"])

def history(path=DEFAULT,hours=24,now=None,include_app_impact=True):
    now=time.time() if now is None else now
    cutoff=now-hours*3600
    rows=[]
    wakes=Counter(); events=Counter(); charge=discharge=covered=0.0
    suspend_ok=suspend_fail=0; suspend_pairs=0; previous=None
    app_time=Counter();app_seconds=Counter();app_battery=Counter();app_coverage=0.0
    sleep_sessions=deque(maxlen=8); policy_events=deque(maxlen=12); latest_policy=None; policy_ts=None
    runtime={'mah':0.,'mah_seconds':0.,'wh':0.,'wh_seconds':0.,'count':0,'ts':None,'battery_name':None}
    for r in _history_rows(path,cutoff,now):
        # Plots need only four battery fields; aggregate full payload once, then release it.
        rows.append({"ts":r["ts"],"battery":{k:r["battery"].get(k) for k in ("pct","temp_c","w","online")}})
        if previous and previous.get('boot') and r.get('boot')==previous.get('boot'):
            ps=previous.get('suspend',{}); ns=r.get('suspend',{})
            if all(isinstance(x.get(k),(int,float)) for x in (ps,ns) for k in ('success','fail')):
                if ns['success']>=ps['success'] and ns['fail']>=ps['fail']:
                    suspend_ok+=ns['success']-ps['success'];suspend_fail+=ns['fail']-ps['fail'];suspend_pairs+=1
        if previous and previous.get('boot') and previous.get('boot')==r.get('boot'):
            try:
                asleep=(r['boottime']-previous['boottime'])-(r['mono']-previous['mono'])
                if asleep>2 and r['boottime']>=previous['boottime'] and r['mono']>=previous['mono']:
                    a=previous['battery']; b=r['battery']; before=a.get('pct'); after=b.get('pct')
                    comparable=a.get('online')==b.get('online')==0 and isinstance(before,(int,float)) and isinstance(after,(int,float)) and before>=after
                    loss=before-after if comparable else None
                    sleep_sessions.append({'before':before,'after':after,'seconds':asleep,'end':r['ts'],'loss_pct':loss,'loss_per_hour':loss*3600/asleep if loss is not None and asleep>=600 else None,'offline_endpoints':comparable})
            except (KeyError,TypeError,ValueError):pass
        previous=r
        impact=r.get("app_cpu_delta")
        if include_app_impact and isinstance(impact,dict):
            secs=impact.get("seconds")
            cpus=impact.get("cpu_usec")
            if isinstance(secs,(int,float)) and 0<secs<=180 and r["ts"]-secs>=cutoff and isinstance(cpus,dict):
                app_coverage+=secs
                for name,us in cpus.items():
                    if isinstance(name,str) and isinstance(us,(int,float)) and 0<=us:
                        app_time[name]+=us/1e6
                        app_seconds[name]+=secs
                        if impact.get("on_battery") is True:app_battery[name]+=us/1e6
        pol=r.get('policy')
        if isinstance(pol,dict):
            latest_policy=pol;policy_ts=r['ts']
            for changed in r.get('policy_changes',[]):
                if isinstance(changed,str):policy_events.append({'ts':r['ts'],'field':changed,'value':pol.get(changed)})
        i=r.get('interval',{})
        # Use only the latest contiguous, awake, unplugged discharge intervals
        # within a short window. Drop prior history at mode changes or gaps.
        if r['ts']>=now-900:
            seconds=i.get('seconds')
            mah=i.get('estimated_mah');wh=i.get('estimated_wh')
            valid=(i.get('valid') is True and i.get('online') is False and r['battery'].get('online')==0
                   and isinstance(seconds,(int,float)) and 0<seconds<=180 and r['ts']-seconds>=now-900
                   and ((isinstance(mah,(int,float)) and math.isfinite(mah) and mah<0)
                        or (isinstance(wh,(int,float)) and math.isfinite(wh) and wh<0)))
            name=r['battery'].get('battery_name')
            if not valid or (runtime['ts'] is not None and (name!=runtime['battery_name'] or abs(r['ts']-seconds-runtime['ts'])>5)):
                runtime={'mah':0.,'mah_seconds':0.,'wh':0.,'wh_seconds':0.,'count':0,'ts':None,'battery_name':None}
            if valid:
                if isinstance(mah,(int,float)) and math.isfinite(mah) and mah<0:
                    runtime['mah']-=mah;runtime['mah_seconds']+=seconds
                if isinstance(wh,(int,float)) and math.isfinite(wh) and wh<0:
                    runtime['wh']-=wh;runtime['wh_seconds']+=seconds
                runtime['count']+=1;runtime['ts']=r['ts'];runtime['battery_name']=name
        if i.get('valid') and isinstance(i.get('estimated_wh'),(int,float)) and r['ts']-i.get('seconds',0)>=cutoff:
            w=i['estimated_wh'];charge+=max(w,0);discharge+=max(-w,0);covered+=i.get('seconds',0)
        if r['ts']-i.get('elapsed_including_suspend_s',i.get('seconds',0))>=cutoff:
            for n,d in i.get('wake_delta',{}).items(): wakes[n]+=d.get('wakeup_count',0)
        for e in r.get('journal',{}).get('events',[]):
            if e.get('ts_us',r['ts']*1e6)>=cutoff*1e6:events.update(e.get('codes',[]))
    app_impact=[]
    for name,cpu_seconds in app_time.most_common(10):
        if cpu_seconds<=0:continue
        ratio=cpu_seconds/app_seconds[name]
        impact="High" if ratio>=0.10 else "Medium" if ratio>=1/60 else "Low"
        app_impact.append({"name":name,"cpu_seconds":cpu_seconds,"battery_cpu_seconds":app_battery[name],
                           "core_pct":100*ratio,"impact":impact,"observed_seconds":app_seconds[name]})
    return {'runtime_discharge':runtime,'app_impact':app_impact,'app_coverage':app_coverage,'rows':rows,'charge_wh':charge,'discharge_wh':discharge,'covered_hours':covered/3600,'wakes':wakes.most_common(8),'events':events.most_common(8),'sleep_sessions':list(sleep_sessions), 'policy_events':list(policy_events), 'latest_policy':latest_policy,'policy_ts':policy_ts,'suspend_ok':suspend_ok if suspend_pairs else None,'suspend_fail':suspend_fail if suspend_pairs else None,'start':max(cutoff, min(rows[0]['ts'],now-60)) if rows else cutoff,'end':now}

def runtime_estimate(b, runtime, now=None):
    """Estimate hours to zero from recent measured discharge and reported capacity."""
    now=time.time() if now is None else now
    if b.get('online')!=0 or b.get('status') not in ('Discharging',None):return None
    if not isinstance(runtime,dict) or runtime.get('count',0)<3:return None
    ts=runtime.get('ts')
    if not isinstance(ts,(int,float)) or not 0<=now-ts<=180:return None
    if runtime.get('battery_name')!=b.get('battery_name'):return None
    pct=b.get('pct')
    if not isinstance(pct,(int,float)) or not math.isfinite(pct) or not 0<=pct<=100:return None
    def valid(x,zero=False):return isinstance(x,(int,float)) and math.isfinite(x) and (x>=0 if zero else x>0)
    # Actual energy/charge counters preferred. SOC x full capacity is a fallback,
    # and uses the same units as the interval drain instead of assuming voltage.
    for field,full,key,min_rate,unit in (
        ('energy_now_wh','energy_full_wh','wh',0.15,'W'),
        ('charge_now_mah','full_mah','mah',20.,'mA'),
    ):
        seconds=runtime.get(key+'_seconds',0);amount=runtime.get(key)
        if not isinstance(seconds,(int,float)) or seconds<180 or not valid(amount):continue
        rate=amount*3600/seconds
        if rate<min_rate:continue
        remaining=b.get(field);capacity=b.get(full)
        if valid(remaining,True) and (not valid(capacity) or remaining<=capacity*1.05):
            source='reported '+('energy' if key=='wh' else 'charge')+' remaining'
        elif valid(capacity):
            remaining=capacity*pct/100;source='reported full capacity × battery level'
        else:continue
        hours=remaining/rate
        if math.isfinite(hours) and hours>=0:
            return {'hours':hours,'rate':rate,'unit':unit,'seconds':seconds,'source':source}
    return None

def preferred_runtime(b, runtime, system_properties=None, now=None):
    """Use the desktop's UPower estimate for a single system battery when valid."""
    now=time.time() if now is None else now
    if b.get('online')!=0:return None
    p=system_properties or {}
    seconds=p.get('TimeToEmpty');stamp=p.get('UpdateTime')
    # DisplayDevice aggregates multiple batteries; our gauge displays one primary
    # battery, so do not attach a combined estimate to an individual pack.
    if (b.get('battery_count')==1 and p.get('IsPresent') is True and p.get('PowerSupply') is True
        and p.get('Type')==2 and p.get('State')==2 and type(seconds) is int and seconds>0
        and type(stamp) is int and 0<=now-stamp<=300):
        return {'hours':seconds/3600,'source':'UPower system estimate','kind':'upower','seconds_to_empty':seconds}
    return runtime_estimate(b,runtime,now)


def daily_app_usage(path=DEFAULT, day=None, now=None, on_battery=False):
    """Local calendar-day CPU share of tracked apps; never battery percentage."""
    now=time.time() if now is None else now
    day=dt.datetime.fromtimestamp(now).date() if day is None else day
    start=dt.datetime.combine(day,dt.time.min).timestamp()
    end=min(now,dt.datetime.combine(day+dt.timedelta(days=1),dt.time.min).timestamp())
    app_time=Counter();coverage=0.
    if end>start:
        for r in _history_rows(path,start,end):
            a=r.get("app_cpu_delta")
            if not isinstance(a,dict):continue
            secs=a.get("seconds");cpus=a.get("cpu_usec")
            # Do not split a cumulative counter interval crossing midnight.
            if not isinstance(secs,(int,float)) or not 0<secs<=180 or r["ts"]-secs<start or r["ts"]>=end:continue
            if not isinstance(cpus,dict) or (on_battery and a.get("on_battery") is not True):continue
            coverage+=secs
            for name,us in cpus.items():
                if isinstance(name,str) and isinstance(us,(int,float)) and math.isfinite(us) and us>0:
                    app_time[name]+=us/1e6
    total=sum(app_time.values())
    return {"day":day,"coverage":coverage,"total_cpu":total,
            "apps":[{"name":name,"cpu_seconds":sec,"share":100*sec/total} for name,sec in app_time.most_common()] if total else []}

def draft(cap, rate):
    if not isinstance(cap,int) or not 50<=cap<=90: raise ValueError('Charge limit must be 50–90%.')
    if not isinstance(rate,int) or not 500<=rate<=3000 or rate%100: raise ValueError('Fixed-PD limit must be 500–3000 mA in 100 mA steps.')
    return f'ERHAI_MAX_SOC={cap}\nERHAI_PD9V_ICL_MA={rate}\n'

def mock():
    now=time.time();rows=[]
    for i in range(121):
        t=now-(120-i)*60
        rows.append({'ts':t,'battery':{'pct':65-i*.15 if i<50 else 57+(i-50)*.2,'temp_c':33+2*math.sin(i/12),'w':-4 if i<50 else 9,'online':int(i>=50)}})
    return {'pct':71,'temp_c':35.8,'w':-4.2,'status':'Discharging','v':3.9,'a':-1.08,'online':0,'full_mah':12000},{},{'cap':90,'wanted_cap':90,'fixed_pd_a':3,'pps_max_a':5,'pps_target_a':5,'buck_icl_a':3,'pps_stop_soc':80,'max_v':4.49,'max_temp':45,'min_temp':-5,'stall':15,'bypass':False,'service_present':True},{'runtime_discharge':{'count':5,'ts':now,'battery_name':None,'mah':83.333333,'mah_seconds':300,'wh':0,'wh_seconds':0},'rows':rows,'charge_wh':8.7,'discharge_wh':3.6,'covered_hours':2,'wakes':[('wakeup6:touchscreen',42),('wakeup1:usb',9)],'events':[('pps',12)],'start':now-7200,'end':now}
