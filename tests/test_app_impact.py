from contextlib import closing
from unittest.mock import patch
import json, pathlib, sqlite3, tempfile, time, unittest, sys
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'ui'))
from telemetry import app_cpu_sample, app_cpu_delta, collect
from model import history, daily_app_usage

class AppImpactTests(unittest.TestCase):
    def test_cgroup_scope_only(self):
        with tempfile.TemporaryDirectory() as d:
            root=pathlib.Path(d)
            base=root/"sys/fs/cgroup/user.slice/user-123.slice/user@123.service/app.slice"
            base.mkdir(parents=True)
            for name in ("app-gnome-org.mozilla.Firefox-22.scope","app-org.gnome.TextEditor.service","unrelated.service"):
                p=base/name;p.mkdir();(p/"cpu.stat").write_text("usage_usec 12345\nuser_usec 10000\n")
            out=app_cpu_sample(root,123)
            self.assertEqual(len(out),2)
            self.assertEqual(out["app-gnome-org.mozilla.Firefox-22.scope"][1:], [12345,"org.mozilla.Firefox"])
            self.assertIsNone(app_cpu_sample(root,456))
    def test_deltas_reset_and_suspend(self):
        old={"app_cpu":{"a":[1,100,"Firefox"],"b":[2,100,"Editor"],"c":[3,100,"Reset"]},"battery":{"online":0}}
        new={"app_cpu":{"a":[1,1000100,"Firefox"],"b":[9,200,"Editor"],"c":[3,2,"Reset"],"d":[4,300,"New"]},"battery":{"online":0},"interval":{"valid":True,"seconds":60}}
        self.assertEqual(app_cpu_delta(old,new),{"seconds":60,"on_battery":True,"cpu_usec":{"Firefox":1000000}})
        new["battery"]["online"]=1
        self.assertFalse(app_cpu_delta(old,new)["on_battery"])
        new["interval"]["valid"]=False
        self.assertIsNone(app_cpu_delta(old,new))
    def test_upgrade_preserves_existing_rows_and_single_baseline(self):
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d);now=time.time()
            def row(ts,mono,cpu):
                return {"ts":ts,"boot":"same","mono":mono,"boottime":mono,"wake":{},"suspend":{"success":0,"fail":0},"cpu":None,"battery":{"online":0,"w":-3,"a":-0.7,"pct":50},"app_cpu":{"app-x.scope":[1,cpu,"x"]}}
            old=row(now-120,100,0);old.pop("app_cpu")
            with closing(sqlite3.connect(p/"telemetry.sqlite3")) as c, c:
                c.execute("CREATE TABLE samples(ts REAL PRIMARY KEY,payload TEXT NOT NULL)")
                c.execute("INSERT INTO samples VALUES (?,?)",(old["ts"],json.dumps(old)))
            with patch("telemetry.sample",side_effect=[row(now-60,160,1000000),row(now,220,3000000)]):
                collect(p,use_journal=False)
                new=collect(p,use_journal=False)
            self.assertEqual(new["app_cpu_delta"]["cpu_usec"],{"x":2000000})
            self.assertNotIn("app_cpu",new)
            with closing(sqlite3.connect(p/"telemetry.sqlite3")) as c, c:
                self.assertEqual(c.execute("SELECT COUNT(*) FROM samples").fetchone()[0],3)
                self.assertEqual(c.execute("SELECT COUNT(*) FROM app_cpu_baseline").fetchone()[0],1)
                self.assertEqual(json.loads(c.execute("SELECT payload FROM samples WHERE ts=?",(old["ts"],)).fetchone()[0]),old)
                self.assertEqual(c.execute("PRAGMA integrity_check").fetchone()[0],"ok")
    def test_daily_cpu_share_including_battery_filter_and_midnight(self):
        import datetime
        day=datetime.date(2026,12,30)
        start=datetime.datetime.combine(day,datetime.time.min).timestamp()
        end=start+86400
        def row(ts,usage,battery):
            return {"ts":ts,"battery":{"pct":50},"app_cpu_delta":{"seconds":60,"cpu_usec":usage,"on_battery":battery}}
        rows=[row(start+20,{"Excluded":9000000},True),
              row(start+120,{"Browser":3000000,"Editor":1000000},True),
              row(start+180,{"Editor":4000000},False),
              row(end,{"Tomorrow":2000000},True)]
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d)
            with closing(sqlite3.connect(p/"telemetry.sqlite3")) as c, c:
                c.execute("CREATE TABLE samples(ts REAL PRIMARY KEY,payload TEXT NOT NULL)")
                c.executemany("INSERT INTO samples VALUES (?,?)",[(r["ts"],json.dumps(r)) for r in rows])
            all_apps=daily_app_usage(p,day,now=end+60)
            self.assertEqual([a["name"] for a in all_apps["apps"]],["Editor","Browser"])
            self.assertAlmostEqual(sum(a["share"] for a in all_apps["apps"]),100)
            self.assertEqual(all_apps["total_cpu"],8)
            battery=daily_app_usage(p,day,now=end+60,on_battery=True)
            self.assertEqual(battery["apps"][0]["name"],"Browser")
            self.assertAlmostEqual(battery["apps"][0]["share"],75)
            self.assertEqual(battery["coverage"],60)
    def test_rank_history_boundaries_and_no_fake_energy(self):
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d);now=time.time()
            def row(ts,secs,usage,on):
                return {"ts":ts,"battery":{"pct":50},"app_cpu_delta":{"seconds":secs,"cpu_usec":usage,"on_battery":on}}
            rows=[row(now-3590,60,{"Excluded":100000000},True),row(now-120,60,{"Firefox":12000000,"Editor":1000000},True),row(now-60,60,{"Firefox":12000000,"Editor":0},False)]
            with closing(sqlite3.connect(p/"telemetry.sqlite3")) as c, c:
                c.execute("CREATE TABLE samples(ts REAL PRIMARY KEY,payload TEXT NOT NULL)")
                c.executemany("INSERT INTO samples VALUES (?,?)",[(r["ts"],json.dumps(r)) for r in rows])
            h=history(p,1,now)
            self.assertEqual([a["name"] for a in h["app_impact"]],["Firefox","Editor"])
            self.assertEqual(h["app_impact"][0]["impact"],"High")
            self.assertEqual(h["app_impact"][0]["battery_cpu_seconds"],12)
            self.assertEqual(h["app_impact"][1]["impact"],"Low")
            self.assertEqual(h["charge_wh"],0)
if __name__=="__main__":unittest.main()
