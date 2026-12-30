#!/usr/bin/python3
"""Candidate API for existing erhai-charging-limits.service; not installed."""
import argparse
import fcntl
import os
import pathlib
import re
import subprocess
import tempfile

CONFIG_REL='etc/erhai/charging-limits.conf'
MARKER_REL='etc/erhai/charge-policy-validated'
THERMAL_REL='sys/module/erhai_otg_glink/parameters/thermal_inhibit'
CAP_REL='sys/module/erhai_otg_glink/parameters/max_soc'
RATE_REL='sys/module/erhai_pps/parameters/pps_pd9v_icl_ma'
SERVICE='erhai-charging-limits.service'

def validated(cap,rate):
    # Keep within the already established 90% / 3 A policy. A smaller
    # cap/rate may be selected; this never touches PPS/VOOC safety settings.
    if type(cap) is not int or not 50<=cap<=90:raise ValueError('Battery limit must be 50–90%.')
    if type(rate) is not int or not 500<=rate<=3000 or rate%100:raise ValueError('Fixed PD rate must be 500–3000 mA in 100 mA steps.')
    return cap,rate

def ready(root):
    # Only a reviewed kernel and separately verified hardware integration are
    # eligible. Do not infer safety just because the module parameter exists.
    marker=root/MARKER_REL
    if not (root/THERMAL_REL).is_file() or not marker.is_file():
        raise RuntimeError('Unified charge policy is not validated; refused.')
    if marker.is_symlink() or (root==pathlib.Path('/') and (marker.stat().st_uid!=0 or marker.stat().st_mode & 0o022)):
        raise RuntimeError('Invalid validation marker ownership/mode.')
    running=(root/'proc/sys/kernel/osrelease').read_text().strip()
    if marker.read_text().strip()!=running:
        raise RuntimeError('Validation is for a different kernel release; refused.')

def parse_config(text):
    vals={}
    for l in text.splitlines():
        if not l or l.startswith('#'):continue
        m=re.fullmatch(r'(ERHAI_MAX_SOC|ERHAI_PD9V_ICL_MA)=(\d+)',l)
        if not m or m[1] in vals:raise ValueError('Invalid charging config.')
        vals[m[1]]=int(m[2])
    if set(vals)!={'ERHAI_MAX_SOC','ERHAI_PD9V_ICL_MA'}:raise ValueError('Missing charging configuration.')
    return validated(vals['ERHAI_MAX_SOC'],vals['ERHAI_PD9V_ICL_MA'])

def set_config(root,cap,rate):
    validated(cap,rate); ready(root)
    p=root/CONFIG_REL
    if p.is_symlink():raise RuntimeError('Refusing symlink config.')
    p.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix='.charging-limits-',dir=p.parent)
    try:
        with os.fdopen(fd,'w') as f:
            f.write(f'ERHAI_MAX_SOC={cap}\nERHAI_PD9V_ICL_MA={rate}\n')
            f.flush();os.fsync(f.fileno());os.fchmod(f.fileno(),0o644)
        os.replace(tmp,p)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

def apply_config(root):
    ready(root)
    p=root/CONFIG_REL
    if p.is_symlink():raise RuntimeError('Refusing symlink config.')
    cap,rate=parse_config(p.read_text())
    # Set only the two existing policy knobs. No direct charger property,
    # bypass vote, thermal latch, watchdog or charge-pump writes.
    for rel,value in ((CAP_REL,cap),(RATE_REL,rate)):
        f=root/rel
        f.write_text(f'{value}\n')
        if int(f.read_text().strip())!=value:raise RuntimeError(f'Kernel did not confirm {rel}.')
    return cap,rate

def main():
    p=argparse.ArgumentParser()
    sub=p.add_subparsers(dest='cmd',required=True)
    sub.add_parser('apply');s=sub.add_parser('set');s.add_argument('cap',type=int);s.add_argument('rate',type=int)
    a=p.parse_args()
    if os.geteuid()!=0:p.error('Root authorization required.')
    root=pathlib.Path('/')
    try:
        if a.cmd=='apply':
            print(apply_config(root))
        else:
            # Serialize configuration requests; the service is the only
            # runtime writer. No new service/polkit rule is installed.
            with open('/run/erhai-charge-settings.lock','w') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX)
                set_config(root,a.cap,a.rate)
                subprocess.run(['/usr/bin/systemctl','restart',SERVICE],check=True)
                print('Existing charging-limits service applied configuration.')
    except (OSError,ValueError,RuntimeError,subprocess.CalledProcessError) as exc:p.exit(1,str(exc)+'\n')
if __name__=='__main__':main()
