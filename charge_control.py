#!/usr/bin/python3 -I
"""Explicit charge settings, not a background charger or a fast-charge controller."""
import argparse
import fcntl
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import time

ROOT = Path('/')
CAP = 'sys/module/erhai_otg_glink/parameters/max_soc'
RATE = 'sys/module/erhai_pps/parameters/pps_pd9v_icl_ma'
ONLINE = 'sys/class/power_supply/erhai-adsp-usb/online'
BYPASS = 'etc/default/erhai-charge'
UNIT = 'etc/systemd/system/erhai-charging-limits.service'
SERVICE = 'erhai-charging-limits.service'
THERMAL = 'sys/module/erhai_otg_glink/parameters/thermal_inhibit'
UNIFIED_MARKER = 'etc/erhai/charge-policy-validated'
V2_HELPER = "/usr/lib/erhai-battery-manager/charge_policy_v2.py"
V2_BASE = "sys/module/erhai_otg_glink/parameters/"
V2_VERSION = V2_BASE+"charge_policy_version"
V2_DELTA = V2_BASE+"charge_resume_delta"
V2_MANUAL = V2_BASE+"manual_bypass"
V2_ACTIVE = V2_BASE+"manual_bypass_active"
UNIFIED_HELPER = '/usr/local/lib/erhai-battery-manager/charge_limits.py'
HELPER = '/usr/lib/erhai-battery-manager/charge_control.py'
# TheMojoMan/oneplus-erhai-linux, erhai/7.3.4 and 7.3.6 source defaults.
UPSTREAM_DEFAULTS = (80, 2000)
COMMAND = re.compile(r"(?m)^ExecStart=/bin/sh -c 'echo (\d+) > /sys/module/erhai_otg_glink/parameters/max_soc; echo (\d+) > /sys/module/erhai_pps/parameters/pps_pd9v_icl_ma'$")


def read(p):
    try: return p.read_text().strip()
    except OSError: return None


def integer(p):
    try: return int(read(p))
    except (TypeError, ValueError): return None


def validate(cap, rate=None):
    if type(cap) is not int or not 50 <= cap <= 90:
        raise ValueError('Battery limit must be 50–90%.')
    if rate is not None and (type(rate) is not int or not 500 <= rate <= 3000 or rate % 100):
        raise ValueError('Fixed PD limit must be 500–3000 mA, in 100 mA steps.')


def trusted(p):
    try:
        s=p.lstat()
        if not stat.S_ISREG(s.st_mode) or s.st_uid!=0 or s.st_mode & 0o022:return False
        # A protected executable in a writable parent can still be replaced.
        # Fail closed on a symlink or non-root-owned/writable directory chain.
        for parent in p.absolute().parents:
            d=parent.lstat()
            if (not stat.S_ISDIR(d.st_mode) or d.st_uid!=0 or d.st_mode & 0o002
                or (d.st_mode & 0o020 and d.st_gid!=0)):return False
        return True
    except OSError:return False


def legacy_unit(root):
    p = root / UNIT
    if not p.exists():
        if any((root / d / SERVICE).exists() for d in ('usr/lib/systemd/system','lib/systemd/system','run/systemd/system')):
            raise RuntimeError('An alternate charging service owns these settings.')
        return None
    data = p.read_text()
    matches = list(COMMAND.finditer(data))
    if len(matches) != 1 or len(re.findall(r'(?m)^\s*ExecStart\s*=', data)) != 1 or re.search(r'(?m)^\s*Exec(?:StartPre|StartPost|Condition)\s*=', data):
        raise RuntimeError('Existing charging service is not a supported configuration.')
    if root == ROOT and not trusted(p):
        raise RuntimeError('Charging service is not root-owned and protected.')
    validate(int(matches[0][1]), int(matches[0][2]))
    return data


def guard_legacy(root):
    if (root / THERMAL).exists():
        raise RuntimeError('Unified policy detected; legacy writer refused.')
    if integer(root / ONLINE) != 0 or any(integer(p/'online') == 1 for p in (root/'sys/class/power_supply').glob('ucsi-source-psy-*')):
        raise RuntimeError('Unplug the charger before applying on this kernel.')
    state = root / BYPASS
    if state.exists():
        text = read(state)
        if text is None or re.findall(r'(?m)^ERHAI_BYPASS_CHARGE=(\d+)$', text) != ['0'] or 'ERHAI_MAX_SOC_SAVED=' in text:
            raise RuntimeError('Turn off bypass and wait for charging policy to settle.')
    stall = root/'sys/module/erhai_pps/parameters/pps_stall_polls'
    if stall.exists() and (integer(stall) or 0) <= 0:
        raise RuntimeError('Charging watchdog is parked; wait for policy recovery.')
    old = integer(root / CAP), integer(root / RATE)
    validate(*old)
    if old[1] is None: raise RuntimeError('Fixed PD limit not reported.')
    return old


def generic_target(root):
    candidates = []
    for p in (root / 'sys/class/power_supply').glob('*'):
        if read(p / 'type') == 'Battery' and read(p / 'scope') != 'Device' and read(p / 'present') != '0':
            candidates.append(p)
    return sorted(candidates, key=lambda p: (p.name != 'BAT0', p.name))[0] if candidates else None


def unified_ready(root):
    marker = root / UNIFIED_MARKER
    unit = root / UNIT
    helper = root / UNIFIED_HELPER.lstrip('/')
    text = read(unit) or ''
    return ((root / THERMAL).is_file() and (root / CAP).is_file() and (root / RATE).is_file()
            and read(marker) is not None and read(marker) == read(root / 'proc/sys/kernel/osrelease')
            and ('ExecStart='+UNIFIED_HELPER+' apply') in text.splitlines()
            and (all(trusted(p) for p in (marker, unit, helper)) if root == ROOT else helper.is_file()))


def unified_v2_ready(root):
    marker=root/UNIFIED_MARKER
    helper=root/V2_HELPER.lstrip("/")
    unit=root/UNIT
    version=integer(root/V2_VERSION)
    return (version in (2,3) and all((root/f).is_file() for f in (CAP,RATE,V2_DELTA,V2_MANUAL,V2_ACTIVE,THERMAL))
            and (version==3 or (read(marker) is not None and read(marker)==read(root/"proc/sys/kernel/osrelease")))
            and ("ExecStart="+V2_HELPER+" apply") in (read(unit) or "").splitlines()
            and (all(trusted(p) for p in ((unit,helper) if version==3 else (marker,unit,helper))) if root==ROOT else helper.is_file())
            and (integer(root/"sys/module/erhai_pps/parameters/pps_stall_polls") or 0)>0)


def capability(root=ROOT):
    """No privileged reads or writes. Probe actual files, never infer from model name."""
    installed = trusted(root / HELPER.lstrip('/')) if root == ROOT else (root / HELPER.lstrip('/')).is_file()
    auth = installed and (shutil.which('pkexec') is not None or os.geteuid() == 0)
    if (root / CAP).is_file() and (root / RATE).is_file():
        out = dict(kind='erhai', cap=integer(root / CAP), rate=integer(root / RATE), available=False, persist=False, auth=False, reason='')
        if integer(root/V2_VERSION) in (2,3):
            ready=unified_v2_ready(root)
            out.update(kind="unified_v2",persist=True,auth=True,available=bool(ready and auth),
                       delta=integer(root/V2_DELTA),manual=read(root/V2_MANUAL) in ("Y","1"),
                       manual_active=read(root/V2_ACTIVE) in ("Y","1"),
                       reason=("Unified settings service required." if integer(root/V2_VERSION)==3 else "Validated unified service required.") if not ready else "Administrator authentication required.")
            return out
        if (root / THERMAL).exists():
            out.update(kind='unified', persist=True, auth=True, available=bool(unified_ready(root) and auth), reason='Validated unified service required.' if not unified_ready(root) else 'Administrator authentication required.')
            return out
        try:
            data = legacy_unit(root)
            out['persist'] = True
            guard_legacy(root)
            out.update(available=auth, auth=True,
                       reason=('Administrator authentication required.' if auth else 'Install the packaged administrator helper.') + (' Existing boot service will be created on Apply.' if data is None else ''))
        except (ValueError, RuntimeError, OSError) as e:
            out['reason'] = str(e)
        return out
    # Avoid falling through to an unrelated battery if vendor controls are incomplete.
    if (root / 'sys/class/power_supply/erhai-adsp-bat').exists():
        return dict(kind='none', available=False, reason='Charging controls not exposed by this kernel.')
    p = generic_target(root)
    if p and (p / 'charge_control_end_threshold').is_file() and integer(p / 'charge_control_end_threshold') is not None:
        direct = os.access(p / 'charge_control_end_threshold', os.W_OK)
        return dict(kind='generic', cap=integer(p / 'charge_control_end_threshold'), battery=p.name, available=direct or auth, persist=False, auth=not direct, reason='Kernel permits direct writes.' if direct else 'Administrator authentication required.' if auth else 'Administrator helper not installed.')
    return dict(kind='none', available=False, reason='Charging controls not exposed by this kernel.')


def write_verified(path, value):
    path.write_text(f'{value}\n')
    if integer(path) != value: raise RuntimeError('Kernel did not confirm '+path.name+'.')


def generic_apply(root, battery, cap):
    validate(cap)
    target = generic_target(root)
    if target is None or target.name != battery or (root / CAP).exists() or (root / RATE).exists() or (root/'sys/class/power_supply/erhai-adsp-bat').exists(): raise RuntimeError('Battery changed or vendor policy owns it; refresh first.')
    path = target / 'charge_control_end_threshold'
    if not path.is_file(): raise RuntimeError('Charge threshold unavailable.')
    start = integer(target / 'charge_control_start_threshold')
    if start is not None and cap <= start: raise ValueError('End threshold must be above the start threshold.')
    write_verified(path, cap)
    return 'Battery threshold applied. Persistence depends on the battery driver.'


def unit_replace(path, text):
    fd, temp = tempfile.mkstemp(prefix='.erhai-charge-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as f:
            f.write(text); f.flush(); os.fsync(f.fileno()); os.fchmod(f.fileno(), 0o644)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp): os.unlink(temp)


def systemctl(*args):
    return subprocess.run(['/usr/bin/systemctl', *args], check=True, capture_output=True, text=True, timeout=30).stdout


def service_apply(root, cap, rate, ctl=systemctl):
    validate(cap, rate)
    old = guard_legacy(root)
    data = legacy_unit(root)
    if data is None: raise RuntimeError('Existing service is missing.')
    if root == ROOT:
        values = ctl('show', '-p', 'FragmentPath', '-p', 'DropInPaths', SERVICE).splitlines()
        if 'FragmentPath=/'+UNIT not in values or 'DropInPaths=' not in values:
            raise RuntimeError('Unexpected unit fragment or drop-in; refused.')
        if ctl('is-enabled', SERVICE).strip() != 'enabled':
            raise RuntimeError('Existing charging service is not enabled for boot; refused.')
    unit = root / UNIT
    new = COMMAND.sub(f"ExecStart=/bin/sh -c 'echo {cap} > /sys/module/erhai_otg_glink/parameters/max_soc; echo {rate} > /sys/module/erhai_pps/parameters/pps_pd9v_icl_ma'", data)
    if new != data:
        backup = unit.with_name(unit.name+'.backup-'+str(time.time_ns()))
        with backup.open('x') as f:
            os.fchmod(f.fileno(), 0o600); f.write(data)
        unit_replace(unit, new)
    started = False
    try:
        ctl('daemon-reload')
        guard_legacy(root)
        started = True
        ctl('restart', SERVICE)  # one existing writer, never alongside a direct sysfs write
        if (integer(root / CAP), integer(root / RATE)) != (cap, rate):
            raise RuntimeError('Charging service did not confirm both values.')
        guard_legacy(root)
    except Exception as e:
        if new != data: unit_replace(unit, data)
        try:
            ctl('daemon-reload')
            if started:
                guard_legacy(root)
                ctl('restart', SERVICE)
                if (integer(root / CAP), integer(root / RATE)) != old:
                    raise RuntimeError('Engine values differ from previous runtime settings.')
        except Exception as rollback:
            raise RuntimeError(f'Apply failed; boot configuration restored, live state needs checking: {rollback}') from e
        raise RuntimeError('Apply failed; previous configuration restored: '+str(e)) from e
    return 'Saved and applied via existing charging service. Fixed PD takes effect on next negotiation.'


def create_service(root, cap, rate, ctl=systemctl):
    """Explicit authenticated first Apply on Erhai; never during installation."""
    validate(cap,rate);old=guard_legacy(root)
    if legacy_unit(root) is not None: raise RuntimeError('Existing service owns these settings.')
    if root == ROOT and 'LoadState=not-found' not in ctl('show','-p','LoadState',SERVICE).splitlines():
        raise RuntimeError('Another service definition exists; refused.')
    path=root/UNIT
    text=("[Unit]\nDescription=Set Erhai charging limits\nAfter=systemd-modules-load.service\n\n"
          "[Service]\nType=oneshot\n"
          f"ExecStart=/bin/sh -c 'echo {cap} > /sys/module/erhai_otg_glink/parameters/max_soc; echo {rate} > /sys/module/erhai_pps/parameters/pps_pd9v_icl_ma'\n"
          "RemainAfterExit=yes\n\n[Install]\nWantedBy=multi-user.target\n")
    path.parent.mkdir(parents=True,exist_ok=True)
    # Exclusive create: never clobber a concurrent service installation.
    with path.open('x') as f:
        os.fchmod(f.fileno(),0o644);f.write(text);f.flush();os.fsync(f.fileno())
    started=False
    try:
        ctl('daemon-reload');guard_legacy(root)
        ctl('enable',SERVICE);started=True;ctl('restart',SERVICE)
        if (integer(root/CAP),integer(root/RATE))!=(cap,rate):raise RuntimeError('Kernel did not confirm both values.')
        guard_legacy(root)
    except Exception as exc:
        try:
            ctl('disable',SERVICE)
            if started:ctl('stop',SERVICE)
        finally:
            # Only remove the exact newly created unit, not external changes.
            if read(path)==text.strip():path.unlink()
            ctl('daemon-reload')
        if started:
            try:
                guard_legacy(root);runtime_apply(root,*old)
            except Exception as rollback:
                raise RuntimeError(f'New service removed; live settings need checking: {rollback}') from exc
        raise RuntimeError('First Apply failed; new service removed: '+str(exc)) from exc
    return 'Created the charging-limits boot service, saved and applied settings. Fixed PD takes effect on next negotiation.'


def runtime_apply(root, cap, rate):
    validate(cap, rate)
    if legacy_unit(root) is not None: raise RuntimeError('Existing service owns these settings.')
    old = guard_legacy(root)
    try:
        write_verified(root / CAP, cap)
        guard_legacy(root)
        write_verified(root / RATE, rate)
        guard_legacy(root)
    except Exception as e:
        try:
            guard_legacy(root)
            if integer(root / CAP) == cap: write_verified(root / CAP, old[0])
            if integer(root / RATE) == rate: write_verified(root / RATE, old[1])
        except Exception as rollback:
            raise RuntimeError(f'Apply failed; live state needs checking: {rollback}') from e
        raise
    return 'Kernel settings applied for this boot. No existing boot service; changes are not persistent.'


def apply_local(cap, rate, info, root=ROOT, delta=None, manual=None):
    """Explicit user Apply only, never from a timer or startup."""
    fresh = capability(root)
    if fresh['kind'] != info['kind'] or not fresh['available']:
        raise RuntimeError(fresh.get('reason', 'Charging capability changed.'))
    if fresh['kind'] == 'generic' and fresh.get('battery') != info.get('battery'):
        raise RuntimeError('Battery changed; refresh first.')
    if not fresh['auth']:
        return generic_apply(root, fresh['battery'], cap) if fresh['kind']=='generic' else runtime_apply(root, cap, rate)
    args = ['generic', fresh['battery'], str(cap)] if fresh['kind']=='generic' else [fresh['kind'], str(cap), str(rate)]
    if fresh["kind"]=="unified_v2":
        if type(delta) is not int or not 1<=delta<=5 or type(manual) is not bool:
            raise ValueError("Invalid unified policy preferences.")
        args.extend((str(delta),str(int(manual))))
    command = ([HELPER] if os.geteuid()==0 else ['/usr/bin/pkexec', HELPER]) + args
    result = subprocess.run(command, capture_output=True, text=True, timeout=180)
    if result.returncode: raise RuntimeError(result.stderr.strip() or 'Authentication cancelled or settings rejected.')
    return result.stdout.strip()


def main():
    p = argparse.ArgumentParser(); sub = p.add_subparsers(dest='mode', required=True)
    for mode in ('erhai','unified'):
        s = sub.add_parser(mode); s.add_argument('cap',type=int); s.add_argument('rate',type=int)
    v2=sub.add_parser("unified_v2")
    for name in ("cap","rate","delta","manual"):v2.add_argument(name,type=int)
    s = sub.add_parser('generic'); s.add_argument('battery'); s.add_argument('cap',type=int)
    a = p.parse_args()
    if os.geteuid() != 0: p.error('Administrator authentication required.')
    try:
        fd = os.open('/run/erhai-charge-settings.lock', os.O_CREAT|os.O_NOFOLLOW|os.O_RDWR, 0o600)
        with os.fdopen(fd, 'w') as lock:
            lockstat=os.fstat(lock.fileno())
            if not stat.S_ISREG(lockstat.st_mode) or lockstat.st_uid!=0 or lockstat.st_mode & 0o022:
                raise RuntimeError('Untrusted charging settings lock.')
            # Unified helper acquires the same lock itself; never nest it.
            if a.mode == "unified_v2":
                validate(a.cap,a.rate)
                if not unified_v2_ready(ROOT):raise RuntimeError("Unified settings service or kernel capability not ready.")
                values=systemctl("show","-p","FragmentPath","-p","DropInPaths",SERVICE).splitlines()
                if "FragmentPath=/"+UNIT not in values or "DropInPaths=" not in values or systemctl("is-enabled",SERVICE).strip()!="enabled":
                    raise RuntimeError("Unexpected existing charging service.")
                print(subprocess.run([V2_HELPER,"set",str(a.cap),str(a.rate),str(a.delta),str(a.manual)],check=True,capture_output=True,text=True,timeout=90).stdout.strip())
                return
            if a.mode == 'unified':
                validate(a.cap,a.rate)
                if not unified_ready(ROOT): raise RuntimeError('Unified integration is not validated.')
                values=systemctl('show','-p','FragmentPath','-p','DropInPaths',SERVICE).splitlines()
                if 'FragmentPath=/'+UNIT not in values or 'DropInPaths=' not in values or systemctl('is-enabled',SERVICE).strip()!='enabled':
                    raise RuntimeError('Unified charging service is not the expected enabled unit.')
                print(subprocess.run([UNIFIED_HELPER,'set',str(a.cap),str(a.rate)], check=True, capture_output=True,text=True,timeout=60).stdout.strip())
                return
            fcntl.flock(lock,fcntl.LOCK_EX)
            if a.mode=='generic': print(generic_apply(ROOT,a.battery,a.cap))
            elif legacy_unit(ROOT) is not None: print(service_apply(ROOT,a.cap,a.rate))
            else: print(create_service(ROOT,a.cap,a.rate))
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as e: p.exit(1,str(e)+'\n')


if __name__ == '__main__': main()
