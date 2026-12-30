from contextlib import closing
import sys,tempfile,pathlib,unittest,json,time,sqlite3
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'ui'))
from model import settings,history,draft,usb_report,wake_display,protocol_from_events
class ModelTests(unittest.TestCase):
    def test_inputs(self):
        self.assertIn('ERHAI_MAX_SOC=90',draft(90,3000))
        for args in [(100,3000),(90,5000),(49,1000),(80,1251)]:
            with self.assertRaises(ValueError):draft(*args)
    def test_parked_limit(self):
        with tempfile.TemporaryDirectory() as d:
            root=pathlib.Path(d);p=root/'sys/module/erhai_otg_glink/parameters';p.mkdir(parents=True);(p/'max_soc').write_text('100')
            p=root/'etc/default';p.mkdir(parents=True);(p/'erhai-charge').write_text('ERHAI_BYPASS_CHARGE=1\nERHAI_MAX_SOC_SAVED=90\n')
            self.assertEqual(settings(root)['wanted_cap'],90);self.assertEqual(settings(root)['cap'],100)
    def test_history_empty(self):
        with tempfile.TemporaryDirectory() as d:self.assertEqual(history(pathlib.Path(d),24)['rows'],[])
    def test_sqlite_history_no_double(self):
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d);now=time.time()
            row={'ts':now-10,'battery':{'pct':50}}
            with closing(sqlite3.connect(p/'telemetry.sqlite3')) as c, c:
                c.execute('CREATE TABLE samples(ts REAL PRIMARY KEY,payload TEXT NOT NULL)')
                c.execute('INSERT INTO samples VALUES (?,?)',(row['ts'],json.dumps(row)))
            (p/'2026-12-30.jsonl').write_text(json.dumps(row)+'\n')
            self.assertEqual(len(history(p,24,now)['rows']),1)
    def test_history_retains_only_chart_fields(self):
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d);now=time.time()
            row={"ts":now-60,"battery":{"pct":50,"temp_c":32,"w":-2,"online":0,"unneeded":123},"policy":{"bypass_requested":True},"policy_changes":["bypass_requested"],"interval":{"valid":True,"seconds":60,"estimated_wh":-0.05},"unused":["big metadata"]*1000}
            with closing(sqlite3.connect(p/"telemetry.sqlite3")) as c, c:
                c.execute("CREATE TABLE samples(ts REAL PRIMARY KEY,payload TEXT NOT NULL)")
                c.execute("INSERT INTO samples VALUES (?,?)",(row["ts"],json.dumps(row)))
            h=history(p,24,now)
            self.assertEqual(h["rows"],[{"ts":row["ts"],"battery":{"pct":50,"temp_c":32,"w":-2,"online":0}}])
            self.assertEqual(h["discharge_wh"],0.05)
            self.assertTrue(h["latest_policy"]["bypass_requested"])
    def test_protocol_not_inferred_from_advertised_pps(self):
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d);u=p/'sys/class/power_supply/ucsi-source-psy-test';u.mkdir(parents=True)
            (u/'online').write_text('1');(u/'usb_type').write_text('C [PD] PD_PPS')
            self.assertEqual(usb_report(p,1),{'type':'USB PD','pps_advertised':None})
            (u/'usb_type').write_text('C PD [PD_PPS]')
            self.assertEqual(usb_report(p,1)['type'],'USB PD PPS')
            self.assertEqual(usb_report(p,0)['type'],'Disconnected')
    def test_wake_labels_preserve_kernel_name(self):
        self.assertEqual(wake_display('wakeup4:ucsi'),('USB-C controller','wakeup4:ucsi'))
    def test_overnight_drain_is_estimate_only_unplugged(self):
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d);now=time.time()
            rows=[
               {'ts':now-8*3600,'boot':'same','mono':100,'boottime':100,'battery':{'pct':60,'online':0},'suspend':{'success':1,'fail':0}},
               {'ts':now-1,'boot':'same','mono':160,'boottime':100+8*3600,'battery':{'pct':57,'online':0},'suspend':{'success':2,'fail':0},'policy':{'bypass_requested':False},'policy_changes':['bypass_requested']},
            ]
            with closing(sqlite3.connect(p/'telemetry.sqlite3')) as c, c:
                c.execute('CREATE TABLE samples(ts REAL PRIMARY KEY,payload TEXT NOT NULL)')
                c.executemany('INSERT INTO samples VALUES (?,?)',[(r['ts'],json.dumps(r)) for r in rows])
            h=history(p,24,now)
            self.assertEqual(h['sleep_sessions'][0]['loss_pct'],3)
            self.assertAlmostEqual(h['sleep_sessions'][0]['seconds'],8*3600-60)
            self.assertEqual(h['suspend_ok'],1)
            self.assertEqual(h['policy_events'][0]['value'],False)
            rows[1]['battery']['online']=1
            with closing(sqlite3.connect(p/'telemetry.sqlite3')) as c, c:c.execute('UPDATE samples SET payload=? WHERE ts=?',(json.dumps(rows[1]),rows[1]['ts']))
            self.assertIsNone(history(p,24,now)['sleep_sessions'][0]['loss_pct'])
    def test_protocol_reverse_latest_first(self):
        events=[(9,'sc8547a: auto: step to curve[2] target_vbat 4535 code 29 (clamped 29)'),(8,'sc8547a: master CP enabled — fastchg delivering (vbus 8628 mV vbat 4257 mV, curr code 35)'),(7,'sc8547a: charger removed, USB route restored'),(6,'erhai_pps: CP slave closing')]
        self.assertEqual(protocol_from_events(events),{'name':'SuperVOOC','ts':9,'request_a':2.9})
        self.assertIsNone(protocol_from_events([(10,'sc8547a: fastchg thermal backstop')]+events))
        self.assertEqual(protocol_from_events([(11,'erhai_pps: CP slave closing'),(10,'sc8547a: auto fast-charge declined')]+events)['name'],'PPS')
        self.assertIsNone(protocol_from_events([(12,'erhai_pps: exit: detach'),(11,'erhai_pps: CP slave closing')]))
    def test_window_boundary_does_not_count_earlier_energy(self):
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d);now=time.time();r={'ts':now-3590,'battery':{'pct':50},'interval':{'valid':True,'seconds':60,'estimated_wh':1}}
            with closing(sqlite3.connect(p/'telemetry.sqlite3')) as c, c:
                c.execute('CREATE TABLE samples(ts REAL PRIMARY KEY,payload TEXT NOT NULL)')
                c.execute('INSERT INTO samples VALUES (?,?)',(r['ts'],json.dumps(r)))
            self.assertEqual(history(p,1,now)['charge_wh'],0)
if __name__=='__main__':unittest.main()
