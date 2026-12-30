import copy
import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import subprocess
import sys

import telemetry as t

def row(a=2.0, v=4.0):
    return {"boot":"same","mono":100,"boottime":150,"battery":{"a":a,"w":a*v,"online":1},
            "suspend":{"success":0,"fail":0},"cpu":{"ticks":100,"idle":60},
            "wake":{"wakeup1:touch":dict.fromkeys(t.WAKE_KEYS,10)}}

class TelemetryTest(unittest.TestCase):
    def next(self, a):
        old=row(a); new=copy.deepcopy(old)
        new["mono"]+=60; new["boottime"]+=60
        new["wake"]["wakeup1:touch"]["wakeup_count"]+=1
        new["cpu"]={"ticks":200,"idle":80}
        return old,new
    def test_charge_math(self):
        x,y=self.next(2); i=t.interval(x,y)
        self.assertAlmostEqual(i["estimated_mah"],100/3)
        self.assertAlmostEqual(i["estimated_wh"],2/15)
        self.assertEqual(i["cpu_busy_pct"],80)
        self.assertEqual(i["wake_delta"]["wakeup1:touch"]["wakeup_count"],1)
    def test_discharge_math(self):
        x,y=self.next(-2); i=t.interval(x,y)
        self.assertAlmostEqual(i["estimated_mah"],-100/3)
        self.assertAlmostEqual(i["estimated_wh"],-2/15)
    def test_suspend_gap_wake_delta(self):
        x,y=self.next(2); y["boottime"]+=120
        i=t.interval(x,y)
        self.assertFalse(i["valid"])
        self.assertNotIn("estimated_wh",i)
        self.assertEqual(i["wake_delta"]["wakeup1:touch"]["wakeup_count"],1)
    def test_suspend_counter(self):
        x,y=self.next(2); y["suspend"]["success"]+=1
        self.assertFalse(t.interval(x,y)["valid"])
    def test_large_gap(self):
        x,y=self.next(2); y["mono"]+=300; y["boottime"]+=300
        self.assertFalse(t.interval(x,y)["valid"])
    def test_reset_and_boot(self):
        x,y=self.next(2); y["wake"]["wakeup1:touch"]["event_count"]=1
        self.assertEqual(t.interval(x,y)["wake_delta"],{})
        y["boot"]="new"; self.assertFalse(t.interval(x,y)["valid"])
    def test_charger_transition(self):
        x,y=self.next(2); y["battery"]["online"]=0
        self.assertNotIn("estimated_wh",t.interval(x,y))
    def test_sign_transition(self):
        x,y=self.next(2); y["battery"]["a"]=-1; y["battery"]["w"]=-4
        self.assertNotIn("estimated_wh",t.interval(x,y))
    def test_journal_safe(self):
        a=t.classify("PPS adapter online pps_max_curr=5000 private user blah")
        self.assertEqual(a["codes"],["pps"])
        self.assertEqual(a["numeric_fields_raw"],{"pps_max_curr":5000})
        self.assertNotIn("private",json.dumps(a))
        self.assertIn("pack_stall",t.classify("pack-stall detected")["codes"])
        self.assertIn("suspend_exit",t.classify("PM: suspend exit")["codes"])
        self.assertIsNone(t.classify("unrelated private mail"))
    def test_wall_clock_jump_excluded(self):
        x,y=self.next(2);x['ts']=1000;y['ts']=9000
        self.assertEqual(t.interval(x,y)['reason'],'wall_clock_changed')
    def test_power_only_integration(self):
        x,y=self.next(2);x['battery']['a']=None;y['battery']['a']=None
        i=t.interval(x,y)
        self.assertAlmostEqual(i['estimated_wh'],2/15)
        self.assertNotIn('estimated_mah',i)
    def test_journal_no_match_is_not_failure(self):
        with patch.object(t.subprocess,'run',return_value=subprocess.CompletedProcess([],1,'','')) as run:
            self.assertEqual(t.journal({'ts':100,'boot':'a'},{'ts':160,'boot':'a'})['status'],'no_matching_kernel_events')
            self.assertIn('-k',run.call_args.args[0])
        with patch.object(t.subprocess,'run',return_value=subprocess.CompletedProcess([],1,'','Permission denied')):
            self.assertEqual(t.journal({'ts':100,'boot':'a'},{'ts':160,'boot':'a'})['status'],'unavailable')
    def test_db_latest_not_stale_sidecar(self):
        import time
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);now=time.time()
            old=row(2);old['ts']=now-120
            prev=copy.deepcopy(old);prev['ts']=now-60;prev['mono']+=60;prev['boottime']+=60
            new=copy.deepcopy(prev);new['ts']=now;new['mono']+=60;new['boottime']+=60
            with t.writer_lock(p),t.closing(t.open_db(p)) as db:
                with db:t.db_insert(db,old);t.db_insert(db,prev)
            (p/'last.json').write_text(json.dumps(old))
            with patch.object(t,'sample',return_value=new):
                result=t.collect(p,use_journal=False)
            self.assertEqual(result['interval']['seconds'],60)
    def test_retention(self):
        import time, sqlite3
        with tempfile.TemporaryDirectory() as tmp, patch.object(t,"LOG_DAYS",2):
            p=Path(tmp); now=time.time()
            with t.writer_lock(p), t.closing(t.open_db(p)) as db:
                with db:
                    t.db_insert(db,{"ts":now-3*86400,"battery":{}})
                    t.db_insert(db,{"ts":now-60,"battery":{}})
                    t.prune(db,now)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM samples").fetchone()[0],1)
            self.assertEqual((p/t.DB_NAME).stat().st_mode & 0o777,0o600)
    def test_migration_idempotent_and_backward_compat(self):
        import time
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp); now=time.time()
            r1={"ts":now-60,"battery":{"temp_c":32},"interval":{}}
            r2={"ts":now-5,"battery":{"temp_c":34},"interval":{}}
            legacy=p/"2026-12-30.jsonl"; legacy.write_text(json.dumps(r1)+"\n"+json.dumps(r2)+"\nbad\n")
            duplicated=p/"2026-12-30.1.jsonl"; duplicated.write_text(json.dumps(r1)+"\n")
            old=legacy.read_bytes(); old2=duplicated.read_bytes()
            self.assertEqual(t.summary(p,24)["totals"]["samples"],2)
            first=t.migrate(p,now); second=t.migrate(p,now)
            self.assertEqual((first["imported"], first["duplicates"],first["retained"]),(2,1,2))
            self.assertEqual((second["imported"],second["duplicates"],second["retained"]),(0,3,2))
            self.assertEqual(t.summary(p,24)["totals"]["samples"],2)
            self.assertEqual(legacy.read_bytes(),old)
            self.assertEqual(duplicated.read_bytes(),old2)
    def test_writer_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            with t.writer_lock(p):
                with self.assertRaises(BlockingIOError): t.migrate(p)
    def test_size_trimming(self):
        import time
        with tempfile.TemporaryDirectory() as tmp, patch.object(t,"DB_SOFT_BYTES",32768):
            p=Path(tmp); now=time.time()
            with t.writer_lock(p), t.closing(t.open_db(p)) as db:
                with db:
                    for i in range(200):
                        t.db_insert(db,{"ts":now-i,"battery":{},"data":"x"*1024})
                    t.prune(db,now)
                self.assertLess(db.execute("SELECT COUNT(*) FROM samples").fetchone()[0],200)
                self.assertLessEqual((p/t.DB_NAME).stat().st_size,32768)
    def test_optional_guard_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            self.assertEqual(t.guard_status(root,100)["status"],"not_present")
            p=root/"run/erhai-battery-guard/status.json"; p.parent.mkdir(parents=True)
            p.write_text(json.dumps({"ts":95,"event":"hot-warning","mode":"observe","temp_c":40,
                                     "latched":False,"error":"private details"}))
            reported=t.guard_status(root,100)
            self.assertEqual(reported["event"],"hot-warning")
            self.assertTrue(reported["error_reported"])
            self.assertNotIn("private",json.dumps(reported))
            self.assertEqual(t.guard_status(root,140)["status"],"stale")
            p.write_text('malformed')
            self.assertEqual(t.guard_status(root,100)["status"],"unavailable_or_invalid")
    def test_policy_fixture(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            paths={
                "etc/default/erhai-charge":"ERHAI_BYPASS_CHARGE=1\nERHAI_MAX_SOC_SAVED=80\n",
                "sys/module/erhai_otg_glink/parameters/max_soc":"100",
                "sys/module/erhai_otg_glink/parameters/thermal_inhibit":"Y",
                "sys/module/erhai_pps/parameters/pps_max_curr_ma":"5000",
                "sys/module/erhai_pps/parameters/pps_pd9v_icl_ma":"2000",
                "sys/module/erhai_pps/parameters/pps_stall_polls":"15",
                "sys/devices/system/cpu/cpufreq/policy0/scaling_max_freq":"1500000",
                "sys/devices/system/cpu/cpufreq/policy0/cpuinfo_max_freq":"3000000",
                "sys/class/thermal/cooling_device0/type":"cpufreq-cpu0",
                "sys/class/thermal/cooling_device0/cur_state":"2",
                "sys/class/power_supply/ucsi-source-psy-x/usb_type":"C [PD] PD_PPS",
                "sys/class/power_supply/ucsi-source-psy-x/current_max":"3000000",
                "sys/class/power_supply/bq27z561-0/health":"Good",
                "sys/class/power_supply/bq27z561-0/cycle_count":"22",
            }
            for k,v in paths.items():
                p=root/k; p.parent.mkdir(parents=True,exist_ok=True); p.write_text(v)
            p=t.policy_sample(root,{"pct":81,"online":1,"w":1.2,"cycle_count":22,"health_state":"Good"})
            self.assertTrue(p["bypass_requested"])
            self.assertEqual(p["max_soc_live_pct"],100)
            self.assertEqual(p["max_soc_configured_pct"],80)
            self.assertTrue(p["configured_limit_reached"])
            self.assertTrue(p["thermal_inhibit"])
            self.assertEqual(p["pps_params"]["pps_max_curr_ma"],5000)
            self.assertEqual(p["pps_params"]["pps_stall_polls"],15)
            self.assertTrue(p["cpu_policies"][0]["cap_active"])
            self.assertEqual(p["cooling_devices"][0]["cur_state"],2)
            self.assertEqual(p["ucsi_ports"][0]["usb_type_active"],"PD")
            self.assertTrue(p["ucsi_ports"][0]["pps_listed"])
            self.assertEqual(p["net_flow_state"],"low_net_charging")
            self.assertEqual(p["cycle_count"],22)
            self.assertEqual(p["battery_health"],"Good")
            # Live cap remains authoritative under coordinated bypass.
            (root/"sys/module/erhai_otg_glink/parameters/max_soc").write_text("85")
            self.assertEqual(t.policy_sample(root,{"pct":81,"online":1,"w":1.2})["max_soc_configured_pct"],85)
            # Strict parser ignores shell substitutions, duplicate keys and other assignments.
            (root/"etc/default/erhai-charge").write_text("ERHAI_BYPASS_CHARGE=$(touch /tmp/no)\nERHAI_MAX_SOC_SAVED=80\nERHAI_MAX_SOC_SAVED=60\n")
            invalid=t.policy_sample(root,{"pct":81,"online":1,"w":-1})
            self.assertIsNone(invalid["bypass_requested"]); self.assertIsNone(invalid["max_soc_saved_pct"])
            self.assertEqual(invalid["net_flow_state"],"net_discharging")
            self.assertIn("bypass_requested",t.policy_changes({"boot":"x","policy":p},{"boot":"x","policy":invalid}))
            self.assertEqual(t.policy_changes({"boot":"a","policy":p},{"boot":"b","policy":invalid}),[])
    def test_policy_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=t.policy_sample(Path(tmp),{"pct":None,"online":None,"w":None})
            self.assertIsNone(p["bypass_requested"])
            self.assertIsNone(p["thermal_inhibit"])
            self.assertEqual(p["ucsi_ports"],[])
            self.assertEqual(p["net_flow_state"],"unknown")
    def test_entrypoint_fixture(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/"fixture"; data=Path(tmp)/"data"
            paths={"sys/class/power_supply/erhai-adsp-bat/current_now":"-1800000",
                   "sys/class/power_supply/erhai-adsp-bat/voltage_now":"4000000",
                   "sys/class/power_supply/erhai-adsp-bat/temp":"320",
                   "sys/class/power_supply/erhai-adsp-usb/online":"1",
                   "proc/sys/kernel/random/boot_id":"foo"}
            for k,v in paths.items():
                p=root/k; p.parent.mkdir(parents=True,exist_ok=True); p.write_text(v)
            cli=[sys.executable,"telemetry.py","--data-dir",str(data)]
            subprocess.run(cli+["sample","--root",str(root)],check=True)
            result=json.loads(subprocess.check_output(cli+["summary"]))
            self.assertEqual(result["latest_battery"]["w"],-7.2)
            self.assertEqual(result["max_battery_temp_c"],32)
            self.assertEqual(result["totals"]["samples"],1)
            self.assertEqual(data.stat().st_mode & 0o777,0o700)
            self.assertTrue((data/t.DB_NAME).exists())
            self.assertEqual(list(data.glob("*.jsonl")),[])

if __name__=="__main__": unittest.main()
