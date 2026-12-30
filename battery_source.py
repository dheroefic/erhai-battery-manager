"""Read-only battery capabilities and measurements for Erhai and standard Linux."""
import math,re
from pathlib import Path

def read(path):
    try:return path.read_text().strip()
    except OSError:return None

def number(path,scale=1,lo=None,hi=None):
    try:
        n=int(read(path))/scale
        if not math.isfinite(n) or lo is not None and n<lo or hi is not None and n>hi:return None
        return n
    except (TypeError,ValueError,OverflowError):return None

def supplies(root):
    return sorted((root/'sys/class/power_supply').glob('*'))

def discover(root=Path('/')):
    ports=supplies(root)
    # The QBG SKU is known to use this exact signed-current interface.
    erhai=root/'sys/class/power_supply/erhai-adsp-bat'
    candidates=[p for p in ports if read(p/'type')=='Battery' and read(p/'scope')!='Device' and read(p/'present')!='0']
    if erhai.is_dir():
        return erhai,True,max(1,len(candidates))
    # Deterministic primary battery rather than incorrect summation of
    # unlike packs. BAT0 first when present, typically the main laptop pack.
    candidates.sort(key=lambda p:(p.name!='BAT0',p.name))
    return (candidates[0] if candidates else None),False,len(candidates)

def source_online(root,erhai):
    adsp=root/'sys/class/power_supply/erhai-adsp-usb'
    if erhai:
        v=number(adsp/'online',lo=0,hi=1)
        if v in (0,1):return v,adsp
    sources=[]
    for p in supplies(root):
        typ=read(p/'type') or ''
        if read(p/'scope')=='Device' or not (typ=='Mains' or typ.startswith('USB') or typ=='Wireless'):continue
        val=number(p/'online',lo=0,hi=1)
        if val in (0,1):sources.append((val,p))
    if not sources:return None,None
    online=[p for v,p in sources if v==1]
    if online:return 1,sorted(online,key=lambda p:(not p.name.startswith('ucsi'),p.name))[0]
    return 0,sources[0][1]

def sample_battery(root=Path('/')):
    bat,erhai,count=discover(root);online,source=source_online(root,erhai)
    empty={'pct':None,'temp_c':None,'v':None,'a':None,'w':None,'status':None,'charge_now_mah':None,'full_mah':None,'energy_now_wh':None,'energy_full_wh':None,'health_pct':None,'health_source':None,'health_state':None,'cycle_count':None,'charge_limit_pct':None}
    b=dict(empty,online=online,battery_name=bat.name if bat else None,battery_count=count,erhai=erhai)
    caps={'battery':bat is not None,'erhai':erhai,'temperature':False,'power':False,'health_pct':False,'health_state':False,'cycle_count':False,'charge_limit':False,'protocol':False,'wakeup':any((root/'sys/class/wakeup').glob('wakeup*')),'suspend_stats':(root/'sys/power/suspend_stats/success').exists(),'cpu_cooling':any((root/'sys/class/thermal').glob('cooling_device*')),'cpu_caps':any((root/'sys/devices/system/cpu/cpufreq').glob('policy*'))}
    if bat:
        status=read(bat/'status');v=number(bat/'voltage_now',1_000_000,0.1,100)
        raw_a=number(bat/'current_now',1_000_000,-100,100)
        raw_w=number(bat/'power_now',1_000_000,-1000,1000)
        if erhai:
            # Verified driver sign: positive is charging, negative discharging.
            a=raw_a;w=a*v if a is not None and v is not None else None
        else:
            # Generic drivers often publish unsigned magnitude. Direction is
            # reliable only with an explicit Charging/Discharging status.
            direction=1 if status=='Charging' else -1 if status=='Discharging' else None
            def signed(x):
                return None if x is None else 0 if x==0 else abs(x)*direction if direction else None
            a=signed(raw_a);w=signed(raw_w)
            if w is None and a is not None and v is not None:w=a*v
            if a is None and w is not None and v is not None:a=w/v
        full=number(bat/'charge_full',lo=1);design=number(bat/'charge_full_design',lo=1)
        efull=number(bat/'energy_full',lo=1);edesign=number(bat/'energy_full_design',lo=1)
        soh=number(bat/'state_of_health',lo=1,hi=100)
        ratio=full/design*100 if full and design else efull/edesign*100 if efull and edesign else None
        health=soh if soh is not None else ratio if ratio is not None and 0<ratio<=120 else None
        b.update(pct=number(bat/'capacity',lo=0,hi=100),temp_c=number(bat/'temp',10,-40,85),v=v,a=a,w=w,status=status,
            charge_now_mah=number(bat/'charge_now',1000,0),full_mah=number(bat/'charge_full',1000,0),
            energy_now_wh=number(bat/'energy_now',1_000_000,0,10000),energy_full_wh=number(bat/'energy_full',1_000_000,0.001,10000),
            health_pct=health,health_source='state_of_health' if soh is not None else 'full/design estimate' if health is not None else None,
            health_state=read(bat/'health'),cycle_count=number(bat/'cycle_count',lo=0,hi=100000),charge_limit_pct=number(bat/'charge_control_end_threshold',lo=0,hi=100))
        for flag,files in {'temperature':('temp',),'power':('power_now','current_now'),'health_pct':('state_of_health','charge_full_design','energy_full_design'),'health_state':('health',),'cycle_count':('cycle_count',),'charge_limit':('charge_control_end_threshold',)}.items():
            caps[flag]=any((bat/f).exists() for f in files)
        caps['power']=(bat/'power_now').exists() or ((bat/'current_now').exists() and (bat/'voltage_now').exists())
        caps['health_pct']=(bat/'state_of_health').exists() or ((bat/'charge_full').exists() and (bat/'charge_full_design').exists()) or ((bat/'energy_full').exists() and (bat/'energy_full_design').exists())
    # Prefer active UCSI reports over a generic ADSP online-only endpoint.
    active_ports=[p for p in supplies(root) if p.name.startswith('ucsi-source-psy-') and number(p/'online')==1]
    report=active_ports[0] if active_ports else source
    raw=read(report/'usb_type') if report else None
    active=re.search(r'\[([^\]]+)\]',raw or '')
    typ=active[1] if active else raw if raw and len(raw.split())==1 else None
    if not typ and report and read(report/'type')=='Mains':typ='AC'
    names={'PD':'USB PD','PD_PPS':'USB PD PPS','C':'USB Type-C','SDP':'USB SDP','DCP':'USB DCP','CDP':'USB CDP'}
    # usb_type lists driver-supported types; only the bracketed selection is active.
    # Non-active PD_PPS is not proof that the attached adapter offers an APDO.
    b['usb_protocol']={'type':'Disconnected' if online==0 else names.get(typ,typ) or 'Not reported','pps_advertised':False if online==0 else True if typ=='PD_PPS' else None}
    caps['protocol']=bool(typ or erhai or any((p/'usb_type').exists() for p in supplies(root)))
    # Retain existing schema for journal and analytics; these are reported, not measured VOOC input.
    b['usb_type']=raw;b['usb_reported_v']=number(report/'voltage_now',1_000_000) if report else None
    b['usb_reported_a']=number(report/'current_now',1_000_000) if report else None
    b['usb_limit_a']=number(report/'current_max',1_000_000) if report else None
    b['usb_limit_v']=number(report/'voltage_max',1_000_000) if report else None
    b['capabilities']=caps
    return b
