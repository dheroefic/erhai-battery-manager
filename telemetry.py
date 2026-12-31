#!/usr/bin/env python3
"""Read-only Erhai power telemetry. All integrations are estimates."""
import argparse
import fcntl
import math
import sqlite3
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import re
import subprocess
import time
from collections import Counter
from battery_source import sample_battery
from temperature_alarm import evaluate as evaluate_temperature_alarm

DEFAULT = Path.home() / ".local/state/erhai-telemetry"
WAKE_KEYS = ("event_count", "wakeup_count", "active_count", "total_time_ms", "prevent_suspend_time_ms")
MAX_GAP = 180
LOG_BYTES = 2_000_000  # max single payload
LOG_DAYS = 14
DB_NAME = "telemetry.sqlite3"
DB_SOFT_BYTES = 48 * 1024 * 1024
DB_HARD_BYTES = 64 * 1024 * 1024

def read(path):
    try:
        return path.read_text().strip()
    except OSError:
        return None

def number(path, scale=1):
    try:
        return int(read(path)) / scale
    except (ValueError, TypeError):
        return None

def guard_status(root, now):
    """Optional sanitized status from separately installed guard (read only)."""
    path=root/"run/erhai-battery-guard/status.json"
    try:
        with path.open() as f:
            row=json.loads(f.read(4096))
        stamp=row.get("ts")
        if type(stamp) not in (int,float) or not 0<=now-stamp<=30:
            return {"status":"stale"}
        mode,event=row.get("mode"),row.get("event")
        if mode not in ("observe","enforce") or event not in (
            "sensor-error","hot-trip","cold-trip","hot-warning","cold-warning","normal"):
            return {"status":"invalid"}
        temp=row.get("temp_c")
        return {"status":"reported","mode":mode,"event":event,
                "latched":row.get("latched") is True,
                "error_reported":bool(row.get("error")),
                "temp_c":temp if type(temp) in (int,float) and -40<=temp<=80 else None}
    except FileNotFoundError:
        return {"status":"not_present"}
    except (OSError, ValueError, TypeError, AttributeError):
        return {"status":"unavailable_or_invalid"}

def bool_value(path):
    value=read(path)
    if value is None: return None
    value=value.lower()
    return True if value in ("1","y","yes","true") else False if value in ("0","n","no","false") else None

def bounded_number(path,low,high,scale=1):
    val=number(path,scale)
    return val if val is not None and low<=val<=high else None

def bypass_config(root):
    # Never source or execute the shell config. Strict integer assignments only;
    # ambiguous duplicates, malformed values and unknown keys are ignored.
    allowed={"ERHAI_BYPASS_CHARGE":(0,1),"ERHAI_MAX_SOC_SAVED":(0,100),
             "ERHAI_PPS_STALL_SAVED":(0,100000)}
    result=dict.fromkeys(allowed)
    seen=set()
    try:
        with (root/"etc/default/erhai-charge").open() as f: lines=f.read(8192).splitlines()
    except OSError: return result
    for line in lines:
        key,sep,value=line.strip().partition("=")
        if not sep or key not in allowed: continue
        if key in seen:
            result[key]=None; continue
        seen.add(key)
        if re.fullmatch(r"\d{1,6}",value):
            n=int(value); lo,hi=allowed[key]
            if lo<=n<=hi: result[key]=n
    return result

def usb_type(value):
    if not value: return None,None
    active=re.findall(r"\[([A-Za-z0-9_+-]+)\]",value)
    options=re.findall(r"[A-Za-z0-9_+-]+",value)
    # UCSI bracket marks selected kernel-reported USB type; listed PPS is a
    # type supported/listed by this interface, not proof of live negotiation.
    if len(active)==1: return active[0],"PD_PPS" in options
    if len(options)==1: return options[0],"PD_PPS" in options
    return None,"PD_PPS" in options

def policy_sample(root,battery):
    sys=root/"sys"
    glink=sys/"module/erhai_otg_glink/parameters"
    pps=sys/"module/erhai_pps/parameters"
    conf=bypass_config(root) if (glink/"max_soc").exists() else dict.fromkeys(("ERHAI_BYPASS_CHARGE","ERHAI_MAX_SOC_SAVED","ERHAI_PPS_STALL_SAVED"))
    requested=conf["ERHAI_BYPASS_CHARGE"]
    requested=bool(requested) if requested is not None else None
    v2=number(glink/"charge_policy_version") in (2,3)
    if v2:requested=bool_value(glink/"manual_bypass")
    live=bounded_number(glink/"max_soc",0,100) if (glink/"max_soc").exists() else battery.get("charge_limit_pct")
    saved=None if v2 else conf["ERHAI_MAX_SOC_SAVED"]
    configured=saved if requested is True and saved is not None and live==100 else live
    if requested is True and live==100 and saved is None: configured=None
    params={key:bounded_number(pps/key,0,1000000) for key in (
        "pps_max_curr_ma","pps_target_curr_ma","pps_pd9v_icl_ma","pps_iclim_ma",
        "pps_fcc_ma","pps_cable_safe_ma","pps_stall_polls","pps_max_volt_mv","pps_target_volt_mv")}
    params.update({key:bool_value(pps/key) for key in ("pps_enable","pps_pd9v_enable","pps_cp_enable")})
    cpu=[]
    for p in sorted((sys/"devices/system/cpu/cpufreq").glob("policy*")):
        scaling=bounded_number(p/"scaling_max_freq",0,100000000)
        hardware=bounded_number(p/"cpuinfo_max_freq",1,100000000)
        cpu.append({"policy":p.name,"scaling_max_khz":scaling,"hardware_max_khz":hardware,
                    "cap_active":scaling<hardware if scaling is not None and hardware is not None else None})
    cooling=[]
    for p in sorted((sys/"class/thermal").glob("cooling_device*")):
        cooling.append({"name":p.name,"type":read(p/"type"),
                        "cur_state":bounded_number(p/"cur_state",0,100000),
                        "max_state":bounded_number(p/"max_state",0,100000)})
    ports=[]
    for p in sorted((sys/"class/power_supply").glob("ucsi-source-psy-*")):
        active,listed=usb_type(read(p/"usb_type"))
        charge_type=read(p/"charge_type")
        ports.append({"name":p.name,"usb_type_active":active,"pps_listed":listed,
                      "online":bounded_number(p/"online",0,1),
                      "current_max_a":bounded_number(p/"current_max",0,100,1000000),
                      "voltage_max_v":bounded_number(p/"voltage_max",0,100,1000000),
                      "charge_type":charge_type})
    # Erhai's existing root-owned thermal profile config takes precedence.
    # Parse known literals only; never source or execute shell settings.
    profile=None
    try:
        text=(root/"etc/default/erhai-thermal").read_text()[:4096]
        matches=re.findall(r"^ERHAI_THERMAL_PROFILE=(performance|balanced|cool|cold|android|stock|perf)$",text,re.M)
        if len(matches)==1:profile=matches[0]
    except OSError:pass
    if not profile: profile=read(sys/"firmware/acpi/platform_profile")
    if not profile:
        for p in sorted((sys/"class/platform-profile").glob("*/profile")):
            profile=read(p)
            if profile: break
    # Optional cached gauge attributes; missing driver interfaces stay null.
    health=battery.get("health_state");cycle=battery.get("cycle_count")
    watts=battery.get("w"); online=battery.get("online")
    flow="unknown"
    if online==0: flow="unplugged"
    elif online==1 and watts is not None:
        flow=("net_discharging" if watts < -.2 else "near_zero" if abs(watts)<=.2
              else "low_net_charging" if watts<2 else "net_charging")
    limit=(battery["pct"]>=configured if battery.get("pct") is not None and configured is not None
           and 0<configured<100 else None)
    return {"bypass_requested":requested,"manual_bypass_active":bool_value(glink/"manual_bypass_active") if v2 else None,"charge_resume_delta":bounded_number(glink/"charge_resume_delta",1,5) if v2 else None,"max_soc_live_pct":live,"max_soc_saved_pct":saved,
            "max_soc_configured_pct":configured,"pps_params":params,
            "thermal_inhibit":bool_value(glink/"thermal_inhibit"),"thermal_profile":profile,
            "cpu_policies":cpu,"cooling_devices":cooling,"ucsi_ports":ports,
            "battery_health":health,"cycle_count":cycle,"net_flow_state":flow,
            "configured_limit_reached":limit}

def policy_changes(old,new):
    # Don't claim a transition on first sample/boot or before field support.
    if not old or old.get("boot")!=new.get("boot") or not old.get("boot"): return []
    a,b=old.get("policy"),new.get("policy")
    if not a or not b: return []
    keys=("bypass_requested","manual_bypass_active","charge_resume_delta","max_soc_live_pct","max_soc_saved_pct","max_soc_configured_pct",
          "pps_params","thermal_inhibit","thermal_profile","cpu_policies","cooling_devices",
          "battery_health","cycle_count","net_flow_state","configured_limit_reached")
    changes=[k for k in keys if a.get(k)!=b.get(k)]
    def ports(row):
        return [(p["name"],p.get("usb_type_active"),p.get("pps_listed"),p.get("online"),p.get("charge_type"))
                for p in row.get("ucsi_ports",[])]
    if ports(a)!=ports(b): changes.append("ucsi_ports")
    return changes

def app_cpu_sample(root=Path("/"), uid=None):
    """Bounded cgroup-v2 desktop-app CPU counters; no /proc scan or wakeups."""
    uid=os.getuid() if uid is None else uid
    base=root/"sys/fs/cgroup/user.slice"/f"user-{uid}.slice"/f"user@{uid}.service"/"app.slice"
    measured={}
    try:
        with os.scandir(base) as entries:
            for index,entry in enumerate(entries):
                if index>=256 or len(measured)>=64: break
                unit=entry.name
                if not unit.startswith("app-") or not unit.endswith((".scope",".service")): continue
                try:
                    if not entry.is_dir(follow_symlinks=False):continue
                    inode=entry.stat(follow_symlinks=False).st_ino
                    raw=(Path(entry.path)/"cpu.stat").read_text()
                    match=re.search(r"^usage_usec (\d+)$",raw,re.M)
                    if not match or entry.stat(follow_symlinks=False).st_ino!=inode:continue
                    # Systemd scope suffix distinguishes instances; keep the actual
                    # escaped app identifier, not process cmdline or document names.
                    name=re.sub(r"-\d+\.scope$","",unit)
                    if name==unit:name=unit.removesuffix(".service").removesuffix(".scope")
                    name=name.removeprefix("app-").removeprefix("gnome-")
                    if name:measured[unit]=[inode,int(match[1]),name[:120]]
                except (OSError,ValueError):continue
    except OSError:return None
    return measured

def app_cpu_delta(old,new):
    """CPU seconds by app, valid counter pairs only; no energy attribution."""
    prev=old.get("app_cpu") if old else None
    current=new.get("app_cpu")
    if not isinstance(prev,dict) or not isinstance(current,dict):return None
    if not new.get("interval",{}).get("valid"):return None
    seconds=new["interval"]["seconds"]
    if not 0<seconds<=MAX_GAP:return None
    total=Counter()
    for key,value in current.items():
        before=prev.get(key)
        if not isinstance(before,list) or len(before)!=3 or before[0]!=value[0]:continue
        delta=value[1]-before[1]
        if delta<0:continue
        total[value[2]]+=delta
    return {"seconds":seconds,"on_battery":old["battery"].get("online")==new["battery"].get("online")==0,
            "cpu_usec":dict(total)} if total else None

def sample(root=Path("/")):
    sys = root / "sys"
    proc = root / "proc"
    b=sample_battery(root)
    wake = {}
    for p in sorted((sys / "class/wakeup").glob("wakeup*")):
        name = read(p / "name")
        if name:
            # Include device path/index; duplicate names are not merged.
            wake[f"{p.name}:{name}"] = {k: number(p/k) for k in WAKE_KEYS}
    thermal = {}
    for p in (sys / "class/thermal").glob("thermal_zone*"):
        name, temp = read(p/"type"), number(p/"temp",1000)
        if name and temp is not None and -40 <= temp <= 180:
            thermal[name] = max(thermal.get(name, -40), temp)
    cpu = None
    try:
        vals = [int(x) for x in read(proc/"stat").splitlines()[0].split()[1:9]]
        cpu = {"ticks":sum(vals), "idle":sum(vals[3:5])}
    except (TypeError, AttributeError, IndexError, ValueError):
        pass
    flags=[]
    if b["online"]==1 and b["w"] is not None and b["w"]<-.2: flags.append("plugged_but_net_battery_discharge")
    return {
        "flags":flags, "guard":guard_status(root,time.time()), "ts":time.time(), "boot":read(proc/"sys/kernel/random/boot_id"),
        "mono":time.monotonic(), "boottime":time.clock_gettime(time.CLOCK_BOOTTIME),
        "battery":b, "policy":policy_sample(root,b), "wake":wake, "thermal_c":thermal, "cpu":cpu,
        "app_cpu":app_cpu_sample(root),
        "gpu_hz":number(sys/"class/devfreq/3d00000.gpu/cur_freq"),
        "suspend":{k:number(sys/"power/suspend_stats"/k) for k in ("success","fail")}
    }

def interval(old, new):
    result = {"valid":False,"reason":"no_prior_sample","wake_delta":{}}
    if not old: return result
    if not old["boot"] or old["boot"] != new["boot"]:
        result["reason"]="boot_changed"; return result
    duration=new["mono"]-old["mono"]
    asleep=(new["boottime"]-old["boottime"])-duration
    if duration <= 0:
        result["reason"]="time_reset"; return result
    result["elapsed_including_suspend_s"]=new["boottime"]-old["boottime"]
    for name, counters in new["wake"].items():
        previous=old["wake"].get(name,{})
        if any(counters[k] is not None and previous.get(k) is not None and counters[k]<previous[k] for k in WAKE_KEYS):
            continue
        delta={k:counters[k]-previous[k] for k in WAKE_KEYS if counters[k] is not None and previous.get(k) is not None}
        if delta: result["wake_delta"][name]=delta
    if old.get("battery",{}).get("battery_name")!=new.get("battery",{}).get("battery_name") and old.get("battery",{}).get("battery_name") is not None:
        result["reason"]="battery_changed";return result
    if "ts" in old and "ts" in new and abs((new["ts"]-old["ts"])-(new["boottime"]-old["boottime"]))>5:
        result["reason"]="wall_clock_changed";return result
    if duration > MAX_GAP or abs(asleep)>2:
        result["reason"]="time_gap_or_suspend"; return result
    if old["suspend"] != new["suspend"]:
        result["reason"]="suspend_counter_changed"; return result
    result.update(valid=True, reason=None, seconds=duration)
    if old["cpu"] and new["cpu"]:
        total=new["cpu"]["ticks"]-old["cpu"]["ticks"]
        idle=new["cpu"]["idle"]-old["cpu"]["idle"]
        if total>0 and 0<=idle<=total: result["cpu_busy_pct"]=100*(total-idle)/total
    a,b=old["battery"],new["battery"]
    if a["online"] is None or a["online"]!=b["online"]:
        result["energy_skipped"]="charger_state_changed_or_unknown"; return result
    if any(x.get("w") is None for x in (a,b)):
        result["energy_skipped"]="missing_sample"; return result
    # A sign change has unknown transition time; omit instead of claiming a split.
    if a["w"]*b["w"]<0:
        result["energy_skipped"]="current_direction_changed"; return result
    result.update(estimated_wh=(a["w"]+b["w"])/2*duration/3600,online=bool(b["online"]))
    if a.get("a") is not None and b.get("a") is not None:
        result["estimated_mah"]=(a["a"]+b["a"])/2*1000*duration/3600
    return result

PATTERNS = [
    ("pps",r"\bpps\b"), ("vooc",r"\b(?:supervooc|svooc|vooc)\b"),
    ("pack_stall",r"pack[-_ ]stall"), ("feed_drop",r"(?:cp|charge|charger)[-_ ]feed[-_ ]drop"),
    ("charge_collapse",r"(?:charg|pps|vooc|vbus).*collapse"),
    ("charge_timeout",r"(?:charg|pps|vooc|vbus).*tim(?:eout|ed out)"),
    ("suspend_entry",r"PM: suspend entry"), ("suspend_exit",r"PM: suspend exit"),
    ("suspend_inhibitor",r"(?:inhibitor|inhibit).*suspend|suspend.*(?:inhibitor|inhibit)"),
]
def classify(message):
    codes=[code for code,pattern in PATTERNS if re.search(pattern,message,re.I)]
    caps={}
    for k in ("pps_max_curr","pps_max_volt","pps_type","real_type"):
        m=re.search(r"\b"+k+r"\s*[:=]\s*(\d+)",message)
        if m: caps[k]=int(m.group(1))
    return {"codes":codes,"numeric_fields_raw":caps} if codes else None

def journal(old, new):
    if not old or old["boot"]!=new["boot"]: return {"status":"no_prior_boot_sample","events":[]}
    if not 0<new["ts"]-old["ts"]<=86400: return {"status":"clock_gap","events":[]}
    since=old["ts"]; until=new["ts"]
    try:
        p=subprocess.run(["journalctl","-k","-b","--no-pager","-o","json","--since",f"@{since:.6f}","--until",f"@{until:.6f}","--grep","(?i)pps|vooc|pack[-_ ]stall|feed[-_ ]drop|collapse|timeout|timed out|suspend|inhibit","-n","200"],
            capture_output=True,text=True,timeout=5,check=False)
        if p.returncode:
            if p.returncode==1 and not p.stdout.strip() and not p.stderr.strip():
                return {"status":"no_matching_kernel_events","events":[]}
            return {"status":"unavailable","events":[]}
        events=[]
        for line in p.stdout.splitlines():
            try:
                row=json.loads(line)
                if not isinstance(row.get("MESSAGE"),str): continue
                if int(row["__REALTIME_TIMESTAMP"])<=int(since*1e6): continue
                classified=classify(row["MESSAGE"])
                if classified: events.append({"ts_us":int(row["__REALTIME_TIMESTAMP"]),**classified})
            except (ValueError, TypeError, KeyError): pass
        return {"status":"bounded_last_200_truncated" if len(p.stdout.splitlines())>=200 else "bounded_last_200","events":events}
    except (OSError, subprocess.TimeoutExpired): return {"status":"unavailable","events":[]}

def last(path):
    try: return json.loads(path.read_text())
    except (OSError,ValueError): return None

@contextmanager
def writer_lock(data_dir):
    # The new collector and migration use the same nonblocking exclusive lock.
    # Stop the previous JSONL writer before migration (it has no such lock).
    os.umask(0o077)
    data_dir.mkdir(mode=0o700,parents=True,exist_ok=True)
    data_dir.chmod(0o700)
    with (data_dir/".writer.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield

def open_db(data_dir):
    path=data_dir/DB_NAME
    fresh=not path.exists()
    db=sqlite3.connect(path,timeout=5)
    try:
        path.chmod(0o600)
        if fresh:
            db.execute("PRAGMA page_size=4096")
            db.execute("PRAGMA auto_vacuum=FULL")
        db.execute("PRAGMA journal_mode=DELETE")
        page_size=db.execute("PRAGMA page_size").fetchone()[0]
        db.execute(f"PRAGMA max_page_count={DB_HARD_BYTES//page_size}")
        db.execute("CREATE TABLE IF NOT EXISTS samples(ts REAL PRIMARY KEY,payload TEXT NOT NULL)")
        db.commit()
        return db
    except BaseException:
        db.close()
        raise

def valid_record(row):
    return (isinstance(row,dict) and type(row.get("ts")) in (int,float)
            and math.isfinite(row["ts"]) and isinstance(row.get("battery"),dict))

def db_insert(db,row):
    if not valid_record(row): raise ValueError("invalid telemetry timestamp or battery payload")
    payload=json.dumps(row,separators=(",",":"),allow_nan=False)
    if len(payload.encode())>LOG_BYTES: raise ValueError("single record too large")
    return db.execute("INSERT OR IGNORE INTO samples(ts,payload) VALUES (?,?)",(row["ts"],payload)).rowcount

def prune(db,now):
    db.execute("DELETE FROM samples WHERE ts < ?", (now-LOG_DAYS*86400,))
    page_size=db.execute("PRAGMA page_size").fetchone()[0]
    while True:
        live=(db.execute("PRAGMA page_count").fetchone()[0]-db.execute("PRAGMA freelist_count").fetchone()[0])*page_size
        if live<=DB_SOFT_BYTES: break
        deleted=db.execute("DELETE FROM samples WHERE ts IN (SELECT ts FROM samples ORDER BY ts LIMIT 100)").rowcount
        if not deleted: break

def legacy_rows(data_dir,cutoff):
    for path in sorted(data_dir.glob("*.jsonl")):
        with path.open() as f:
            for line in f:
                try:
                    row=json.loads(line)
                except ValueError:
                    continue
                if valid_record(row) and row["ts"]>=cutoff:
                    yield row

def migrate(data_dir,now=None):
    now=time.time() if now is None else now
    imported=0; duplicate=0
    with writer_lock(data_dir),closing(open_db(data_dir)) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            prune(db,now)
            for row in legacy_rows(data_dir,now-LOG_DAYS*86400):
                inserted=db_insert(db,row)
                imported+=inserted
                duplicate+=1-inserted
                if inserted: prune(db,now)
            prune(db,now)
        count=db.execute("SELECT COUNT(*) FROM samples").fetchone()[0]
    return {"imported":imported,"duplicates":duplicate,"retained":count,"legacy_files_unchanged":True}

def iter_rows(data_dir,cutoff):
    path=data_dir/DB_NAME
    if path.exists():
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
            for (payload,) in db.execute("SELECT payload FROM samples WHERE ts>=? ORDER BY ts",(cutoff,)):
                yield json.loads(payload)
    else:
        # Read-only pre-migration compatibility; never double count database + originals.
        seen=set()
        for row in legacy_rows(data_dir,cutoff):
            if row["ts"] not in seen:
                seen.add(row["ts"])
                yield row

def collect(data_dir, root=Path("/"), use_journal=True):
    with writer_lock(data_dir),closing(open_db(data_dir)) as db:
        prev=db.execute("SELECT payload FROM samples ORDER BY ts DESC LIMIT 1").fetchone()
        old=json.loads(prev[0]) if prev else None
        # Keep only one transactional baseline; historical payloads store
        # deltas, not repeated full cgroup counter snapshots.
        db.execute("CREATE TABLE IF NOT EXISTS app_cpu_baseline(id INTEGER PRIMARY KEY CHECK(id=1), ts REAL NOT NULL, payload TEXT NOT NULL)")
        prior=db.execute("SELECT ts,payload FROM app_cpu_baseline WHERE id=1").fetchone()
        if old and prior and prior[0]==old["ts"]:
            try:old["app_cpu"]=json.loads(prior[1])
            except (TypeError,ValueError):pass
        row=sample(root)
        row["interval"]=interval(old,row)
        row["app_cpu_delta"]=app_cpu_delta(old,row)
        app_baseline=row.pop("app_cpu",None)
        row["policy_changes"]=policy_changes(old,row)
        row["journal"]=journal(old,row) if use_journal else {"status":"disabled","events":[]}
        with db:
            db.execute("BEGIN IMMEDIATE")
            prune(db,row["ts"])
            if not db_insert(db,row): raise ValueError("timestamp collision; sample not written")
            db.execute("INSERT INTO app_cpu_baseline(id,ts,payload) VALUES(1,?,?) ON CONFLICT(id) DO UPDATE SET ts=excluded.ts,payload=excluded.payload",
                       (row["ts"],json.dumps(app_baseline,separators=(",",":"))))
            prune(db,row["ts"])
        # Keep last.json for old readers/rollback. No JSONL samples are appended.
        temp=data_dir/"last.tmp"
        with temp.open("w") as f: json.dump(row,f)
        os.replace(temp,data_dir/"last.json")
        return row

def summary(data_dir,hours):
    cutoff=time.time()-hours*3600
    agg=Counter(); wakes=Counter(); events=Counter(); changes=Counter(); max_temp={}; newest=None; bat_max=None
    for row in iter_rows(data_dir.resolve(),cutoff):
        if not newest or row["ts"]>newest["ts"]: newest=row
        agg["samples"]+=1
        changes.update(row.get("policy_changes",[]))
        guard=row.get("guard",{})
        agg["guard_status_"+guard.get("status","not_recorded")]+=1
        if guard.get("status")=="reported": agg["guard_event_"+guard["event"]]+=1
        for flag in row.get("flags",[]): agg["samples_"+flag]+=1
        bt=row["battery"].get("temp_c")
        if bt is not None: bat_max=bt if bat_max is None else max(bt,bat_max)
        i=row.get("interval",{})
        if not i.get("valid"): agg["skipped_intervals"]+=1
        elif "estimated_wh" in i and row["ts"]-i.get("seconds",0)>=cutoff:
            wh,mah=i["estimated_wh"],i.get("estimated_mah")
            agg["integrated_seconds"]+=i["seconds"]
            label="charge" if wh>=0 else "discharge"
            agg[f"estimated_{label}_wh"]+=abs(wh)
            if mah is not None: agg[f"estimated_{label}_mah"]+=abs(mah)
            if i["online"] and wh<0:
                agg["plugged_net_draining_seconds"]+=i["seconds"]
                agg["estimated_plugged_net_drain_wh"]+=abs(wh)
        else: agg["skipped_energy_intervals"]+=1
        for k,w in i.get("wake_delta",{}).items(): wakes[k]+=w.get("wakeup_count",0)
        for k,v in row.get("thermal_c",{}).items(): max_temp[k]=max(v,max_temp.get(k,v))
        for e in row.get("journal",{}).get("events",[]): events.update(e["codes"])
    return {"hours":hours,"totals":dict(agg),"top_wakeup_count_deltas":wakes.most_common(10),
            "max_sensor_temp_c":max_temp,"max_battery_temp_c":bat_max,"journal_classification_counts":dict(events),
            "latest_battery":newest["battery"] if newest else None,
            "latest_guard":newest.get("guard") if newest else None,
            "latest_policy":newest.get("policy") if newest else None,
            "policy_change_counts":dict(changes),
            "note":"Sample-based net battery energy, not wall-adapter input energy; omitted gaps/suspend. Wake counters are not process-energy measurements."}

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--data-dir",type=Path,default=DEFAULT)
    s=p.add_subparsers(dest="command",required=True)
    c=s.add_parser("sample"); c.add_argument("--root",type=Path,default=Path("/")); c.add_argument("--no-journal",action="store_true")
    r=s.add_parser("summary"); r.add_argument("--hours",type=float,default=24)
    s.add_parser("migrate",help="import retained JSONL once old timer/service are stopped")
    args=p.parse_args()
    if args.command=="sample":
        row=collect(args.data_dir,args.root,not args.no_journal and args.root==Path("/"))
        if args.root==Path("/") and args.data_dir==DEFAULT:
            # Alarm failure must never prevent the battery sample from being saved.
            try:evaluate_temperature_alarm(row,args.data_dir)
            except (OSError,RuntimeError,ValueError,subprocess.SubprocessError) as exc:
                print(f'Temperature alarm unavailable: {exc}',file=__import__('sys').stderr)
    elif args.command=="migrate": print(json.dumps(migrate(args.data_dir),indent=2))
    elif args.hours>0: print(json.dumps(summary(args.data_dir,args.hours),indent=2))
    else: p.error("--hours must be positive")
if __name__=="__main__": main()
