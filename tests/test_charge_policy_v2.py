import tempfile, unittest, stat
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch
from settings import charge_policy_v2 as p
from charge_control import capability, V2_HELPER, HELPER, UNIT

class V2(unittest.TestCase):
    def put(self,root,rel,v):
        f=root/rel;f.parent.mkdir(parents=True,exist_ok=True);f.write_text(str(v));return f
    def fixture(self,root):
        for rel,v in [(p.VERSION,2),(p.CAP,90),(p.RATE,3000),(p.DELTA,2),(p.MANUAL,"N"),(p.ACTIVE,"N"),(p.THERMAL,"Y"),(p.STALL,15),
                      ("proc/sys/kernel/osrelease","test-b9"),(p.MARKER,"test-b9"),(V2_HELPER.lstrip("/"),"helper"),(HELPER.lstrip("/"),"helper"),
                      (UNIT,"ExecStart="+V2_HELPER+" apply\n")]:
            self.put(root,rel,v)
    def test_root_owned_parent_permissions(self):
        def mode(bits,uid=0,gid=0,kind=stat.S_IFDIR):
            return SimpleNamespace(st_mode=kind|bits,st_uid=uid,st_gid=gid)
        self.assertTrue(p.trusted_parent_mode(mode(0o755)))
        self.assertTrue(p.trusted_parent_mode(mode(0o775)))
        self.assertFalse(p.trusted_parent_mode(mode(0o775,gid=1000)))
        self.assertFalse(p.trusted_parent_mode(mode(0o777)))
        self.assertFalse(p.trusted_parent_mode(mode(0o755,uid=1000)))
        self.assertFalse(p.trusted_parent_mode(mode(0o755,kind=stat.S_IFLNK)))
    def test_marker_and_version(self):
        with tempfile.TemporaryDirectory() as d:
            r=Path(d);self.fixture(r)
            self.assertTrue(p.ready(r))
            self.assertEqual(capability(r)["kind"],"unified_v2")
            (r/p.MARKER).write_text("b8")
            self.assertFalse(p.ready(r));self.assertFalse(capability(r)["available"])
            (r/p.MARKER).write_text("test-b9");(r/p.STALL).write_text("0")
            self.assertFalse(p.ready(r))
    def test_v3_capability_without_marker(self):
        with tempfile.TemporaryDirectory() as d:
            r=Path(d);self.fixture(r)
            (r/p.VERSION).write_text("3");(r/p.MARKER).unlink()
            self.assertTrue(p.ready(r))
            self.assertEqual(capability(r)["kind"],"unified_v2")
            self.assertTrue(capability(r)["available"])
            (r/p.STALL).write_text("0")
            self.assertFalse(p.ready(r));self.assertFalse(capability(r)["available"])
            (r/p.STALL).write_text("15");(r/UNIT).write_text("old service")
            self.assertFalse(capability(r)["available"])
    def test_apply_order_and_readback(self):
        with tempfile.TemporaryDirectory() as d:
            r=Path(d);self.fixture(r);p.save(r,(80,2000,3,1))
            events=[];real=p.write
            def record(root,rel,val):events.append((rel,val));real(root,rel,val)
            with patch.object(p,"write",side_effect=record):
                self.assertEqual(p.apply_config(r),(80,2000,3,1))
            self.assertEqual(events[0],(p.MANUAL,1));self.assertEqual((r/p.THERMAL).read_text(),"Y")
            self.assertEqual((r/p.STALL).read_text(),"15")
            p.save(r,(85,2500,2,0));events.clear()
            with patch.object(p,"write",side_effect=record):self.assertEqual(p.apply_config(r),(85,2500,2,0))
            self.assertEqual(events[-1],(p.MANUAL,0))
    def test_fallback_boot_keeps_only_cap_and_rate(self):
        with tempfile.TemporaryDirectory() as d:
            r=Path(d);self.fixture(r);(r/p.MARKER).unlink()
            self.put(r,"etc/default/erhai-charge","ERHAI_BYPASS_CHARGE=0\n")
            p.save(r,(85,2000,3,1))
            self.assertIn("Legacy cap/rate applied",p.apply_boot(r))
            self.assertEqual((r/p.CAP).read_text().strip(),"85")
            self.assertEqual((r/p.RATE).read_text().strip(),"2000")
            self.assertEqual((r/p.MANUAL).read_text(),"N")
            self.assertEqual((r/p.DELTA).read_text(),"2")
            self.put(r,"etc/default/erhai-charge","ERHAI_BYPASS_CHARGE=1\n")
            with self.assertRaises(RuntimeError):p.apply_boot(r)
            (r/p.VERSION).write_text("3");(r/p.STALL).write_text("0")
            with self.assertRaises(RuntimeError):p.apply_boot(r)
    def test_invalid_and_conservative(self):
        for vals in [(100,3000,2,0),(90,5000,2,0),(85,3000,0,0),(90,3000,6,0),(90,3000,2,2)]:
            with self.assertRaises(ValueError):p.validate(*vals)
        self.assertEqual(p.conservative((90,2000,4,0),(80,3000,2,1)),(80,2000,4,1))
        with self.assertRaises(ValueError):p.parse_config("max_soc=90\nfixed_pd_ma=3000\nresume_delta=2\nmanual_bypass=0\nmanual_bypass=1")
if __name__=="__main__":unittest.main()
