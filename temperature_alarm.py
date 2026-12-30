"""Advisory temperature notifications using the existing awake-only collector."""
import fcntl
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

CONFIG = Path.home()/'.config/erhai-power-manager/temperature-alarms.json'
DEFAULTS = {'enabled':True, 'low':5, 'high':42}
STATE = 'temperature-alarm-state.json'


def validate(config):
    if not isinstance(config,dict) or set(config)!=set(DEFAULTS) or type(config['enabled']) is not bool:
        raise ValueError('Invalid temperature alarm settings.')
    lo,hi=config['low'],config['high']
    if type(lo) is not int or type(hi) is not int or not -5<=lo<=15 or not 35<=hi<=45:
        raise ValueError('Low alarm: −5 to 15°C; high alarm: 35 to 45°C.')
    return dict(config)


def load(path=CONFIG):
    try:return validate(json.loads(path.read_text()))
    except FileNotFoundError:return dict(DEFAULTS)
    except (OSError,ValueError,TypeError):return dict(DEFAULTS,enabled=False)


def atomic_json(path, value):
    path.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix='.temperature-',dir=path.parent)
    try:
        with os.fdopen(fd,'w') as f:
            json.dump(value,f,separators=(',',':'));f.flush();os.fchmod(f.fileno(),0o600)
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)


def save(config,path=CONFIG):
    atomic_json(path,validate(config))


def classify(temp, config, previous='normal'):
    if not config['enabled']:return 'disabled'
    if type(temp) not in (int,float) or not math.isfinite(temp) or not -40<=temp<=85:return None
    if temp>=config['high']:return 'high'
    if temp<=config['low']:return 'low'
    # Hysteresis avoids repeated alarms at the threshold. Do not latch across
    # sensor errors or use CPU/SoC temperature as the battery temperature.
    if previous=='high' and temp>config['high']-2:return 'high'
    if previous=='low' and temp<config['low']+2:return 'low'
    return 'normal'


def message(kind,temp,threshold,test=False):
    title='DANGER — Battery too '+('hot' if kind=='high' else 'cold')
    if test:title='TEST — '+title
    body=f"Battery temperature: {temp:.1f}°C (alarm {threshold}°C). "
    body+=('Test only — no hardware changes.' if test else 'Check the device and unplug charging if needed. Notification only; kernel protection is independent.')
    return title,body


def notify(kind,temp,threshold,test=False):
    executable=shutil.which('notify-send')
    if not executable:raise RuntimeError('Desktop notifications require notify-send (libnotify-bin).')
    title,body=message(kind,temp,threshold,test)
    result=subprocess.run([executable,'-a','Erhai Battery Manager','-i','battery-symbolic','-u','critical','-h','string:desktop-entry:io.erhai.PowerManager',title,body],capture_output=True,text=True,timeout=4)
    if result.returncode:raise RuntimeError(result.stderr.strip() or 'Desktop notification was not delivered.')
    return True


def show_prompt(kind,temp,threshold,test=False):
    """Launch only on threshold crossing / explicit test, in a collected user unit.

    A separate unit is needed because the sampling oneshot exits immediately.
    It disappears when OK is pressed; GNOME decides window activation/stacking.
    """
    executable=shutil.which('systemd-run')
    script=Path(__file__).resolve().with_name('temperature_prompt.py')
    if not executable or not script.is_file():raise RuntimeError('Temperature popup unavailable.')
    unit='erhai-temperature-alarm-'+('test' if test else kind)
    args=[executable,'--user','--collect','--quiet','--unit='+unit,'/usr/bin/python3',str(script),kind,str(temp),str(threshold)]
    if test:args.append('--test')
    result=subprocess.run(args,capture_output=True,text=True,timeout=4)
    if result.returncode:
        # Do not open another dialog while this warning waits for acknowledgement.
        if subprocess.run(['/usr/bin/systemctl','--user','is-active','--quiet',unit+'.service'],timeout=1,check=False).returncode==0:return True
        raise RuntimeError(result.stderr.strip() or 'Temperature popup could not be started.')
    return True


def alert_user(kind,temp,threshold,test=False):
    errors=[];sent=False
    try:show_prompt(kind,temp,threshold,test);sent=True
    except (OSError,RuntimeError,subprocess.SubprocessError) as exc:errors.append(str(exc))
    try:notify(kind,temp,threshold,test);sent=True
    except (OSError,RuntimeError,subprocess.SubprocessError) as exc:errors.append(str(exc))
    if not sent:raise RuntimeError('; '.join(errors))
    return True


def existing_guard_notifies(row,kind):
    guard=row.get('guard') or {}
    if guard.get('status')!='reported' or not str(guard.get('event','')).startswith('hot-' if kind=='high' else 'cold-'):return False
    try:return subprocess.run(['/usr/bin/systemctl','--user','is-active','--quiet','erhai-battery-guard-notify.service'],timeout=1,check=False).returncode==0
    except (OSError,subprocess.SubprocessError):return False


def evaluate(row,data_dir,config_path=CONFIG,send=alert_user,guard_notifies=existing_guard_notifies,prompt=show_prompt):
    """Called only on a real existing telemetry sample, never wakes the machine."""
    config=load(config_path);temp=row.get('battery',{}).get('temp_c')
    path=data_dir/STATE
    # The collector already serializes samples; additionally serialize notification
    # transitions in case of an overlapping manually invoked sample.
    with (data_dir/'.temperature-alarm.lock').open('a') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return
        try:prior=json.loads(path.read_text())
        except (OSError,ValueError):prior={}
        if not isinstance(prior,dict):prior={}
        identity=[row.get('boot'),row.get('battery',{}).get('battery_name'),config['low'],config['high'],config['enabled']]
        previous=prior.get('state','normal') if prior.get('identity')==identity else 'normal'
        kind=classify(temp,config,previous)
        if kind is None:return  # no fabricated sample and no re-arm from sensor error
        if kind==previous and prior.get('identity')==identity:return
        if kind in ('high','low'):
            now=time.time()
            retry=prior.get('failed_at')
            if prior.get('identity')==identity and prior.get('failed_kind')==kind and type(retry) in (int,float) and 0<=now-retry<300:
                return
            try:
                if guard_notifies(row,kind):prompt(kind,temp,config[kind])
                else:send(kind,temp,config[kind])
            except (OSError,RuntimeError,subprocess.SubprocessError):
                # Do not fork notify-send each minute when the desktop session is unavailable.
                atomic_json(path,{'identity':identity,'state':'normal','failed_kind':kind,'failed_at':now})
                raise
        # Only latch successfully sent / guard-handled transitions.
        atomic_json(path,{'identity':identity,'state':kind})
