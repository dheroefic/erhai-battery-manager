from battery_guard import classify,read_temp,throttle
from pathlib import Path
from tempfile import TemporaryDirectory
for t,e in [(None,'sensor-error'),(49,'cold-trip'),(50,'cold-trip'),(51,'cold-warning'),(100,'cold-warning'),(101,'normal'),(399,'normal'),(400,'hot-warning'),(419,'hot-warning'),(420,'hot-trip'),(450,'hot-trip')]:
 assert classify(t)==e,(t,classify(t))
assert classify(400,400)=='hot-trip'
with TemporaryDirectory() as d:
 root=Path(d); g=root/'class/power_supply/erhai-adsp-bat';g.mkdir(parents=True); (g/'temp').write_text('370')
 assert read_temp(root)==370
 p=root/'devices/system/cpu/cpufreq/policy0';p.mkdir(parents=True)
 for k,v in [('scaling_max_freq',3000000),('scaling_min_freq',400000),('cpuinfo_max_freq',3000000)]: (p/k).write_text(str(v))
 old={};throttle(root,old);assert (p/'scaling_max_freq').read_text()=='1500000';assert old['policy0']['before']==3000000
 (p/'scaling_max_freq').write_text('1000000');throttle(root,old);assert (p/'scaling_max_freq').read_text()=='1000000'
 print('PASS: boundary temperatures, invalid sensor, ADSP fallback, CPU clamp never raises max')
