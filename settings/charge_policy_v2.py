#!/usr/bin/python3 -I
"""B9 kernel-owned policy. Existing boot service is the only sysfs writer."""
import argparse
import fcntl
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
ROOT=Path("/")
BASE="sys/module/erhai_otg_glink/parameters/"
VERSION=BASE+"charge_policy_version"
CAP=BASE+"max_soc"
DELTA=BASE+"charge_resume_delta"
MANUAL=BASE+"manual_bypass"
ACTIVE=BASE+"manual_bypass_active"
RATE="sys/module/erhai_pps/parameters/pps_pd9v_icl_ma"
STALL="sys/module/erhai_pps/parameters/pps_stall_polls"
THERMAL=BASE+"thermal_inhibit"
CONFIG="etc/erhai/charging-limits-v2.conf"
MARKER="etc/erhai/charge-policy-validated"
SERVICE="erhai-charging-limits.service"
FIELDS=("max_soc","fixed_pd_ma","resume_delta","manual_bypass")

def trusted_parent_mode(st):
    # Root:root group-writable directories are root-controlled. Do not
    # accept symlinks, non-root owners, other writable, or non-root group write.
    return (stat.S_ISDIR(st.st_mode) and st.st_uid==0
            and not st.st_mode & 0o002
            and (not st.st_mode & 0o020 or st.st_gid==0))

def trusted(p,root):
    if p.is_symlink() or not p.is_file():return False
    if root!=ROOT:return True
    try:
        st=p.lstat()
        return (stat.S_ISREG(st.st_mode) and st.st_uid==0
                and not st.st_mode & 0o022
                and all(trusted_parent_mode(q.lstat()) for q in p.parents))
    except OSError:
        return False

def ready(root):
    version=(root/VERSION).read_text().strip() if (root/VERSION).is_file() else ""
    return (version in ("2","3")
            and all((root/f).is_file() for f in (CAP,RATE,DELTA,MANUAL,ACTIVE,THERMAL,STALL))
            and (version=="3" or (trusted(root/MARKER,root)
            and (root/MARKER).read_text().strip()==(root/"proc/sys/kernel/osrelease").read_text().strip()))
            and int((root/STALL).read_text().strip())>0)

def validate(cap,rate,delta,manual):
    if type(cap) is not int or not 50<=cap<=90:raise ValueError("Charge limit must be 50–90%.")
    if type(rate) is not int or not 500<=rate<=3000 or rate%100:raise ValueError("Fixed PD current 500–3000mA in 100mA steps.")
    if type(delta) is not int or not 1<=delta<=5:raise ValueError("Resume hysteresis must be 1–5%.")
    if type(manual) is not int or manual not in (0,1):raise ValueError("Invalid bypass request.")
    return cap,rate,delta,manual

def as_bool(text):
    if text in ("Y","1"):return 1
    if text in ("N","0"):return 0
    raise ValueError("Invalid kernel boolean")

def read_runtime(root):
    return validate(*(int((root/rel).read_text().strip()) for rel in (CAP,RATE,DELTA)),as_bool((root/MANUAL).read_text().strip()))

def parse_config(text):
    vals={}
    for line in text.splitlines():
        if not line or line.startswith("#"):continue
        m=re.fullmatch(r"([a-z_]+)=(\d+)",line)
        if not m or m[1] in vals or m[1] not in FIELDS:raise ValueError("Invalid config")
        vals[m[1]]=int(m[2])
    if set(vals)!=set(FIELDS):raise ValueError("Incomplete policy config")
    return validate(*(vals[k] for k in FIELDS))

def save(root,values):
    values=validate(*values)
    p=root/CONFIG
    if p.is_symlink() or (p.exists() and not trusted(p,root)):raise RuntimeError("Untrusted config")
    p.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix=".charging-v2-",dir=p.parent)
    try:
        with os.fdopen(fd,"w") as f:
            f.write("".join(f"{k}={v}\n" for k,v in zip(FIELDS,values)))
            f.flush();os.fsync(f.fileno());os.fchmod(f.fileno(),0o644)
        os.replace(tmp,p)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

def write(root,rel,value):
    p=root/rel
    p.write_text(f"{value}\n")
    r=p.read_text().strip()
    if (as_bool(r) if rel==MANUAL else int(r))!=value:
        raise RuntimeError("Readback mismatch: "+rel)

def conservative(old,want):
    return min(old[0],want[0]),min(old[1],want[1]),max(old[2],want[2]),max(old[3],want[3])

def apply_config(root):
    if not ready(root):raise RuntimeError("Unified kernel capability or policy gate not ready; refused.")
    if not trusted(root/CONFIG,root):raise RuntimeError("Untrusted configuration.")
    old=read_runtime(root);want=parse_config((root/CONFIG).read_text())
    # Hold before changing limits; release last. Tighten before relaxing.
    changes=list(zip((CAP,RATE,DELTA),old[:3],want[:3]))
    changes.sort(key=lambda x: x[2]>x[1] if x[0]!=DELTA else x[2]<x[1])
    try:
        if want[3] and not old[3]:write(root,MANUAL,1)
        for rel,before,value in changes:
            if value!=before:write(root,rel,value)
        if not want[3] and old[3]:write(root,MANUAL,0)
        if read_runtime(root)!=want:raise RuntimeError("Concurrent policy change.")
    except (OSError,ValueError,RuntimeError) as exc:
        safe=conservative(old,want)
        # Never loosen the live policy during recovery.
        live=read_runtime(root)
        if safe[3] and not live[3]:write(root,MANUAL,1)
        for rel,before,value in zip((CAP,RATE,DELTA),live[:3],safe[:3]):
            if (rel!=DELTA and before>value) or (rel==DELTA and before<value):write(root,rel,value)
        raise RuntimeError("Conservative rollback attempted; inspect readback: "+str(exc)) from exc
    return want

def apply_boot(root):
    """A single service across kernels. Never write a manual vote on fallback."""
    if ready(root):
        return apply_config(root)
    version=(root/VERSION).read_text().strip() if (root/VERSION).is_file() else ""
    if version=="3":
        raise RuntimeError("V3 capability/watchdog not ready.")
    if not all((root/f).is_file() for f in (CAP,RATE,STALL)):
        return "No Erhai legacy charge controls; no writes."
    if not trusted(root/CONFIG,root):
        raise RuntimeError("Untrusted configuration.")
    state=root/"etc/default/erhai-charge"
    # Existing fallback service only manages cap/rate, not a parked legacy hold.
    if not state.is_file() or re.findall(r"(?m)^ERHAI_BYPASS_CHARGE=(\d+)$",state.read_text())!=["0"] or "ERHAI_MAX_SOC_SAVED=" in state.read_text():
        raise RuntimeError("Legacy holder may own policy; no writes.")
    if int((root/STALL).read_text().strip())<=0:
        raise RuntimeError("Legacy watchdog parked; no writes.")
    cap,rate,_,_=parse_config((root/CONFIG).read_text())
    before=(int((root/CAP).read_text().strip()),int((root/RATE).read_text().strip()))
    changes=list(zip((CAP,RATE),before,(cap,rate)))
    changes.sort(key=lambda x:x[2]>x[1])
    for rel,old,value in changes:
        if old!=value:write(root,rel,value)
    return "Legacy cap/rate applied; no manual vote changed."

def lock(path):
    fd=os.open(path,os.O_CREAT|os.O_NOFOLLOW|os.O_RDWR,0o600)
    f=os.fdopen(fd,"w")
    st=os.fstat(f.fileno())
    if not stat.S_ISREG(st.st_mode) or st.st_uid!=0 or st.st_mode & 0o022:
        f.close();raise RuntimeError("Untrusted policy lock.")
    fcntl.flock(f,fcntl.LOCK_EX)
    return f

def main():
    parser=argparse.ArgumentParser()
    sub=parser.add_subparsers(dest="mode",required=True)
    sub.add_parser("apply")
    setter=sub.add_parser("set")
    for k in FIELDS:setter.add_argument(k,type=int)
    b=sub.add_parser("bypass");b.add_argument("action",choices=("on","off","toggle"))
    a=parser.parse_args()
    if os.geteuid()!=0:parser.error("Administrator authentication required.")
    try:
        if a.mode=="apply":
            with lock("/run/erhai-charge-apply.lock"):print(apply_boot(ROOT))
        else:
            if not ready(ROOT):raise RuntimeError("Unified kernel capability or policy gate not ready; refused.")
            unit=subprocess.run(["/usr/bin/systemctl","show","-p","FragmentPath","-p","DropInPaths",SERVICE],check=True,capture_output=True,text=True,timeout=20).stdout.splitlines()
            if "FragmentPath=/etc/systemd/system/erhai-charging-limits.service" not in unit or "DropInPaths=" not in unit:
                raise RuntimeError("Unexpected charging service.")
            if not trusted(ROOT/"etc/systemd/system/erhai-charging-limits.service",ROOT) or "ExecStart=/usr/lib/erhai-battery-manager/charge_policy_v2.py apply" not in (ROOT/"etc/systemd/system/erhai-charging-limits.service").read_text().splitlines():
                raise RuntimeError("Unexpected service implementation.")
            with lock("/run/erhai-charge-settings.lock"):
                old=read_runtime(ROOT)
                if a.mode=="set":
                    want=validate(*(getattr(a,k) for k in FIELDS))
                else:
                    if not trusted(ROOT/CONFIG,ROOT):raise RuntimeError("Untrusted configuration.")
                    configured=parse_config((ROOT/CONFIG).read_text())
                    value=1 if a.action=="on" else 0 if a.action=="off" else 1-configured[3]
                    want=validate(*configured[:3],value)
                save(ROOT,want)
                try:
                    subprocess.run(["/usr/bin/systemctl","restart",SERVICE],check=True,timeout=60)
                    if read_runtime(ROOT)!=want:raise RuntimeError("Service readback differs.")
                except Exception:
                    save(ROOT,conservative(old,want))
                    raise RuntimeError("Apply failed; conservative choices persisted. Inspect live values.")
                print("Saved and applied through the existing charging service.")
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as exc:parser.exit(1,str(exc)+"\n")
if __name__=="__main__":main()
