#!/usr/bin/env python3
"""Runs in the GNOME user session, never as root."""
import json,pathlib,subprocess,time
p=pathlib.Path('/run/erhai-battery-guard/status.json')
last=None
while True:
    try:
        d=json.loads(p.read_text())
        if time.time()-d['ts']>45: raise ValueError('stale')
        event=d['event']
        key=(event,d['latched'],bool(d['error']))
        if key!=last and (event!='normal' or d['latched']):
            temp=d.get('temp_c')
            body=f"Battery: {temp if temp is not None else 'unknown'} °C. {event}."
            if d['mode']=='observe':
                body+=' Monitor only: unplug charger if unsafe.'
            elif d['error']:
                body+=' Protection could not be confirmed: unplug charger.'
            else:
                body+=' Thermal hold latched; input/pack current still needs verification.'
            titles={'hot-trip':'DANGER — Battery too hot','cold-trip':'DANGER — Battery too cold','sensor-error':'DANGER — Battery sensor unavailable','hot-warning':'Battery temperature rising','cold-warning':'Battery temperature low'}
            title=titles.get(event,'Battery protection active')
            subprocess.run(['notify-send','-a','Erhai Battery Manager','-i','battery-symbolic','-u','critical' if 'trip' in event or event=='sensor-error' or d['latched'] else 'normal',title,body],timeout=5,check=False)
        last=key
    except (OSError,ValueError,KeyError,subprocess.TimeoutExpired):
        pass
    time.sleep(5)
