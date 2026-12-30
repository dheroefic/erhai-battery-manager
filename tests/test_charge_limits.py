import sys,tempfile,pathlib,unittest
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'settings'))
from charge_limits import *
class TestLimits(unittest.TestCase):
    def make(self,p,rel,val):
        f=p/rel; f.parent.mkdir(parents=True,exist_ok=True);f.write_text(val);return f
    def test_guard_and_apply(self):
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d)
            cap=self.make(p,CAP_REL,'90');rate=self.make(p,RATE_REL,'3000')
            with self.assertRaises(RuntimeError):set_config(p,80,2000)
            self.assertEqual(cap.read_text(),'90')
            self.make(p,THERMAL_REL,'Y')
            self.make(p,'proc/sys/kernel/osrelease','test-b5')
            self.make(p,MARKER_REL,'test-b4')
            with self.assertRaises(RuntimeError):set_config(p,80,2000)
            self.make(p,MARKER_REL,'test-b5')
            set_config(p,80,2000);self.assertEqual(apply_config(p),(80,2000))
            self.assertEqual(cap.read_text().strip(),'80');self.assertEqual(rate.read_text().strip(),'2000')
            self.assertEqual((p/THERMAL_REL).read_text(),'Y')
    def test_invalid(self):
        for a,b in [(100,3000),(90,5000),(49,2000),(80,0),(80,1351)]:
            with self.assertRaises(ValueError):validated(a,b)
        with self.assertRaises(ValueError):parse_config('ERHAI_MAX_SOC=90\nERHAI_PD9V_ICL_MA=3000\necho bad')
if __name__=='__main__':unittest.main()
