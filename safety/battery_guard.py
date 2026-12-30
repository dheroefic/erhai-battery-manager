#!/usr/bin/env python3
"""Erhai battery temperature guard. Observation is default; enforcement requires a dedicated kernel inhibit."""
import argparse, json, os, pathlib, subprocess, time
from decimal import Decimal

def number(path):
    try: return int(path.read_text().strip())
    except (OSError, ValueError): return None

def read_temp(root):
    for name in ('bq27z561-0','erhai-adsp-bat'):
        val=number(root/'class/power_supply'/name/'temp')
        if val is not None and -400 <= val <= 800:
            return val
    return None

def classify(temp, hot=420, cold=50):
    if temp is None: return 'sensor-error'
    if temp >= hot: return 'hot-trip'
    if temp <= cold: return 'cold-trip'
    if temp >= hot-20: return 'hot-warning'
    if temp <= cold+50: return 'cold-warning'
    return 'normal'

def throttle(root, previous):
    # cpufreq user QoS cap supplements kernel cooling; only reduce, never
    # raise a pre-existing user or kernel limit. No GPU/thermal-trip writes.
    for p in sorted((root/'devices/system/cpu/cpufreq').glob('policy*')):
        maxf=p/'scaling_max_freq'
        current=number(maxf); minimum=number(p/'scaling_min_freq')
        physical=number(p/'cpuinfo_max_freq')
        if None in (current,minimum,physical): raise RuntimeError(f'{p.name}: missing frequency')
        cap=min(current,max(minimum,physical//2))
        if current > cap:
            previous.setdefault(p.name, {'before': current, 'cap': cap})
            maxf.write_text(str(cap))
            actual=number(maxf)
            if actual is None or actual > cap: raise RuntimeError(f'{p.name}: clamp not confirmed')
            previous[p.name]['cap']=actual

def atomic_json(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_name(path.name+'.tmp')
    tmp.write_text(json.dumps(data,sort_keys=True)+'\n')
    tmp.chmod(0o644)
    tmp.replace(path)

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--hot',type=int,default=42,choices=range(35,43))
    ap.add_argument('--cold',type=int,default=5,choices=range(5,16))
    ap.add_argument('--interval',type=int,default=5,choices=range(2,31))
    ap.add_argument('--enforce',action='store_true')
    ap.add_argument('--once',action='store_true')
    args=ap.parse_args()
    root=pathlib.Path('/sys')
    inhibit=root/'module/erhai_otg_glink/parameters/thermal_inhibit'
    persistent=pathlib.Path('/var/lib/erhai-battery-guard/latch.json')
    status=pathlib.Path('/run/erhai-battery-guard/status.json')
    if args.enforce and (os.geteuid()!=0 or not inhibit.is_file()):
        ap.error('enforcement requires root and dedicated kernel thermal_inhibit; observation mode is available')
    latch={}
    if args.enforce and persistent.exists():
        latch=json.loads(persistent.read_text())
    last=None
    while True:
        t=read_temp(root); event=classify(t,args.hot*10,args.cold*10)
        trip=event in ('hot-trip','cold-trip','sensor-error')
        err=None
        if args.enforce and (trip or latch):
            if trip:
                latch.setdefault('reason',event)
                latch['hot']=bool(latch.get('hot') or event=='hot-trip')
                latch.setdefault('cpu',{})
                atomic_json(persistent,latch)
            try:
                inhibit.write_text('1\n')
                if inhibit.read_text().strip().lower() not in ('1','y'):
                    raise RuntimeError('thermal vote not latched')
                if latch.get('hot'):
                    throttle(root,latch.setdefault('cpu',{}))
                atomic_json(persistent,latch)
            except (OSError,RuntimeError) as ex:
                err=str(ex)
        data={'temp_c':None if t is None else t/10,'event':event,'mode':'enforce' if args.enforce else 'observe','latched':bool(latch),'error':err,'ts':int(time.time())}
        atomic_json(status,data)
        key=(event,bool(latch),err)
        if key!=last: print(json.dumps(data),flush=True); last=key
        if args.once: break
        time.sleep(args.interval)
if __name__=='__main__': main()
