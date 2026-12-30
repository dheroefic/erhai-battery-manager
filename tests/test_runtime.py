from contextlib import closing
import json, pathlib, sqlite3, tempfile, time, unittest, sys
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'ui'))
from model import history,runtime_estimate

class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.now=time.time()
        self.b={"pct":74,"status":"Discharging","online":0,"full_mah":12350,"battery_name":"BAT"}
        self.stats={"count":3,"ts":self.now-1,"battery_name":"BAT","mah":50,"mah_seconds":180,"wh":0.2,"wh_seconds":180}

    def test_reported_full_times_soc_over_measured_rate(self):
        r=runtime_estimate(self.b,self.stats,self.now)
        self.assertAlmostEqual(r["hours"],12350*.74/1000)
        self.assertEqual(r["unit"],"mA")
        self.assertEqual(r["rate"],1000)

    def test_energy_counter_and_zero_remaining(self):
        b=dict(self.b,energy_now_wh=20,energy_full_wh=40,charge_now_mah=200)
        self.assertAlmostEqual(runtime_estimate(b,self.stats,self.now)["hours"],5)
        self.assertEqual(runtime_estimate(dict(b,energy_now_wh=0),self.stats,self.now)["hours"],0)

    def test_reject_plugged_stale_mismatched_or_short_samples(self):
        self.assertIsNone(runtime_estimate(dict(self.b,online=1),self.stats,self.now))
        self.assertIsNone(runtime_estimate(dict(self.b,battery_name="OTHER"),self.stats,self.now))
        self.assertIsNone(runtime_estimate(self.b,dict(self.stats,count=2),self.now))
        self.assertIsNone(runtime_estimate(self.b,dict(self.stats,ts=self.now-181),self.now))
        self.assertIsNone(runtime_estimate(self.b,dict(self.stats,mah_seconds=60),self.now))
        self.assertIsNone(runtime_estimate(self.b,dict(self.stats,mah=0.01),self.now))
        self.assertIsNone(runtime_estimate(dict(self.b,status="Charging"),self.stats,self.now))

    def test_recent_contiguous_window_resets_on_invalid_interval(self):
        now=self.now
        def row(ts,valid=True,online=False):
            return {"ts":ts,"battery":{"pct":74,"online":int(online),"battery_name":"BAT"},
                    "interval":{"valid":valid,"online":online,"seconds":60,"estimated_mah":-20,"estimated_wh":-.08}}
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d)
            rows=[row(now-300),row(now-240),row(now-180),row(now-120,False),row(now-60),row(now-1)]
            with closing(sqlite3.connect(p/"telemetry.sqlite3")) as c, c:
                c.execute("CREATE TABLE samples(ts REAL PRIMARY KEY,payload TEXT NOT NULL)")
                c.executemany("INSERT INTO samples VALUES (?,?)",[(r["ts"],json.dumps(r)) for r in rows])
            h=history(p,24,now)
            self.assertEqual(h["runtime_discharge"]["count"],2)
            self.assertIsNone(runtime_estimate(self.b,h["runtime_discharge"],now))
            with closing(sqlite3.connect(p/"telemetry.sqlite3")) as c, c:
                r=row(now-120)
                c.execute("UPDATE samples SET payload=? WHERE ts=?",(json.dumps(r),r["ts"]))
            h=history(p,24,now)
            self.assertEqual(h["runtime_discharge"]["count"],6)
            self.assertAlmostEqual(runtime_estimate(self.b,h["runtime_discharge"],now)["rate"],1200)

if __name__=="__main__":unittest.main()
