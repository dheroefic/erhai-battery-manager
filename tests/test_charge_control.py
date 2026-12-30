import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from pathlib import Path
from charge_control import (CAP,RATE,ONLINE,BYPASS,UNIT,THERMAL,UPSTREAM_DEFAULTS,HELPER,
                            SERVICE,capability,guard_legacy,legacy_unit,runtime_apply,service_apply,
                            generic_apply,validate,COMMAND,UNIFIED_MARKER,UNIFIED_HELPER,create_service)

class ChargeControlTests(unittest.TestCase):
    def put(self, root, rel, value):
        p=root/rel;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(str(value));return p
    def fixture(self,root,unit=True):
        for f,v in ((CAP,90),(RATE,3000),(ONLINE,0),(BYPASS,'ERHAI_BYPASS_CHARGE=0\n')):self.put(root,f,v)
        if unit:self.put(root,UNIT,"[Service]\nType=oneshot\nExecStart=/bin/sh -c 'echo 90 > /sys/module/erhai_otg_glink/parameters/max_soc; echo 3000 > /sys/module/erhai_pps/parameters/pps_pd9v_icl_ma'\nRemainAfterExit=yes\n")
    def test_defaults_match_verified_upstream(self):
        self.assertEqual(UPSTREAM_DEFAULTS,(80,2000))
        for args in [(100,3000),(90,5000),(49,2000),(80,1301)]:
            with self.assertRaises(ValueError):validate(*args)
    def test_guard_charger_and_bypass(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);self.fixture(p)
            self.put(p,ONLINE,1)
            with self.assertRaisesRegex(RuntimeError,'Unplug'):guard_legacy(p)
            self.put(p,ONLINE,0);self.put(p,BYPASS,'ERHAI_BYPASS_CHARGE=1\n')
            with self.assertRaisesRegex(RuntimeError,'bypass'):guard_legacy(p)
            self.put(p,BYPASS,'ERHAI_BYPASS_CHARGE=0\nERHAI_MAX_SOC_SAVED=90\n')
            with self.assertRaisesRegex(RuntimeError,'bypass'):guard_legacy(p)
            self.assertEqual((p/CAP).read_text(),'90')
    def test_parked_watchdog_refused(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);self.fixture(p);self.put(p,'sys/module/erhai_pps/parameters/pps_stall_polls',0)
            with self.assertRaisesRegex(RuntimeError,'watchdog'):guard_legacy(p)
    def test_service_is_only_writer(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d); self.fixture(p);calls=[]; original=(p/UNIT).read_text()
            def ctl(*args):
                calls.append(args)
                if args==('restart',SERVICE):
                    self.assertEqual((p/CAP).read_text(),'90');self.assertEqual((p/RATE).read_text(),'3000')
                    m=COMMAND.search((p/UNIT).read_text());self.put(p,CAP,m[1]);self.put(p,RATE,m[2])
            self.assertIn('Saved',service_apply(p,80,2000,ctl))
            self.assertEqual(calls,[('daemon-reload',),('restart',SERVICE)])
            self.assertEqual((p/CAP).read_text(),'80');self.assertEqual((p/RATE).read_text(),'2000')
            self.assertEqual(next((p/UNIT).parent.glob(SERVICE+'.backup-*')).read_text(),original)
            self.assertIn('RemainAfterExit=yes',(p/UNIT).read_text())
            self.assertEqual((p/BYPASS).read_text(),'ERHAI_BYPASS_CHARGE=0\n')
    def test_service_mismatch_restores_original(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);self.fixture(p);old=(p/UNIT).read_text();calls=[]
            def ctl(*args):
                calls.append(args)
                if args==('restart',SERVICE):
                    m=COMMAND.search((p/UNIT).read_text());self.put(p,CAP,m[1]);self.put(p,RATE,3000)
            with self.assertRaisesRegex(RuntimeError,'previous configuration restored'):service_apply(p,80,2000,ctl)
            self.assertEqual((p/UNIT).read_text(),old);self.assertEqual((p/CAP).read_text(),'90')
            self.assertEqual(calls.count(('restart',SERVICE)),2)
    def test_runtime_only_without_service(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);self.fixture(p,False)
            self.assertIn('not persistent',runtime_apply(p,80,2000));self.assertEqual((p/RATE).read_text().strip(),'2000')
            self.fixture(p)
            with self.assertRaisesRegex(RuntimeError,'service owns'):runtime_apply(p,80,2000)
    def test_incompatible_unit_refuses(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);self.fixture(p);self.put(p,UNIT,'ExecStart=/usr/bin/custom\n')
            self.assertFalse(capability(p)['available']);self.assertRaises(RuntimeError,legacy_unit,p)
    def test_unified_never_falls_back_to_legacy(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);self.fixture(p);self.put(p,THERMAL,'N')
            self.assertEqual(capability(p)['kind'],'unified');self.assertFalse(capability(p)['available'])
            with self.assertRaisesRegex(RuntimeError,'Unified'):guard_legacy(p)
    def test_first_apply_creates_one_boot_service(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);self.fixture(p,False);calls=[]
            def ctl(*args):
                calls.append(args)
                if args==('restart',SERVICE):
                    self.assertEqual((p/CAP).read_text(),'90')
                    m=COMMAND.search((p/UNIT).read_text());self.put(p,CAP,m[1]);self.put(p,RATE,m[2])
            self.assertIn('Created',create_service(p,80,2000,ctl))
            self.assertEqual(calls,[('daemon-reload',),('enable',SERVICE),('restart',SERVICE)])
            self.assertEqual((p/RATE).read_text(),'2000')
            with self.assertRaises(RuntimeError):create_service(p,80,2000,ctl)
    def test_first_apply_failure_removes_only_new_service(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);self.fixture(p,False);calls=[]
            def ctl(*args):
                calls.append(args)
                if args==('restart',SERVICE):raise RuntimeError('fake failure')
            with self.assertRaisesRegex(RuntimeError,'new service removed'):create_service(p,80,2000,ctl)
            self.assertFalse((p/UNIT).exists());self.assertEqual((p/CAP).read_text().strip(),'90')
    def test_existing_service_never_direct_even_if_sysfs_writable(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);self.fixture(p)
            c=capability(p);self.assertTrue(c['persist']);self.assertTrue(c['auth'])
            (p/UNIT).unlink();c=capability(p);self.assertTrue(c['persist']);self.assertTrue(c['auth'])
    def test_authorized_apply_uses_fixed_packaged_helper_no_shell(self):
        from charge_control import apply_local
        info={'kind':'erhai','available':True,'auth':True,'persist':True}
        with patch('charge_control.capability',return_value=info), patch('charge_control.os.geteuid',return_value=1000), patch('charge_control.subprocess.run',return_value=SimpleNamespace(returncode=0,stdout='Applied',stderr='')) as run:
            self.assertEqual(apply_local(80,2000,info),'Applied')
            self.assertEqual(run.call_args.args[0],['/usr/bin/pkexec',HELPER,'erhai','80','2000'])
            self.assertNotIn('shell',run.call_args.kwargs)
        with patch('charge_control.capability',return_value=info), patch('charge_control.os.geteuid',return_value=1000), patch('charge_control.subprocess.run',return_value=SimpleNamespace(returncode=126,stdout='',stderr='')) as run:
            with self.assertRaisesRegex(RuntimeError,'Authentication cancelled'):apply_local(80,2000,info)
            self.assertEqual(run.call_count,1)
    def test_trusted_rejects_user_writable_parent(self):
        from charge_control import trusted
        from types import SimpleNamespace
        import stat
        p=Path('/usr/lib/erhai-battery-manager/charge_control.py')
        def attrs(path):
            if path==p:return SimpleNamespace(st_mode=stat.S_IFREG|0o755,st_uid=0,st_gid=0)
            mode=0o775 if path==p.parent else 0o755
            return SimpleNamespace(st_mode=stat.S_IFDIR|mode,st_uid=0,st_gid=1000 if path==p.parent else 0)
        with patch('pathlib.Path.lstat',autospec=True,side_effect=attrs):self.assertFalse(trusted(p))
    def test_generic_does_not_bypass_vendor_policy(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);base='sys/class/power_supply/erhai-adsp-bat/'
            self.put(p,base+'type','Battery');self.put(p,base+'charge_control_end_threshold',90)
            with self.assertRaisesRegex(RuntimeError,'vendor policy'):generic_apply(p,'erhai-adsp-bat',80)
    def test_generic_battery_threshold(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);base='sys/class/power_supply/BAT0/'
            self.put(p,base+'type','Battery');self.put(p,base+'charge_control_end_threshold',90);self.put(p,base+'charge_control_start_threshold',70)
            self.assertEqual(capability(p)['kind'],'generic')
            with self.assertRaises(ValueError):generic_apply(p,'BAT0',60)
            with self.assertRaises(RuntimeError):generic_apply(p,'BAT1',80)
            generic_apply(p,'BAT0',80);self.assertEqual((p/(base+'charge_control_end_threshold')).read_text().strip(),'80')
    def test_ucsi_online_blocks_legacy_even_if_adsp_offline(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);self.fixture(p);self.put(p,'sys/class/power_supply/ucsi-source-psy-test/online',1)
            with self.assertRaisesRegex(RuntimeError,'Unplug'):guard_legacy(p)

if __name__=='__main__':unittest.main()
