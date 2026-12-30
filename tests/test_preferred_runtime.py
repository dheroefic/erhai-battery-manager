import sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'ui'))
from model import preferred_runtime

class PreferredRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.battery={'online':0,'status':'Discharging','battery_count':1,'battery_name':'BAT0','pct':50,'full_mah':10000}
        self.local={'count':3,'ts':1000,'battery_name':'BAT0','mah':500,'mah_seconds':180,'wh':0,'wh_seconds':0}
        self.props={'Type':2,'State':2,'PowerSupply':True,'IsPresent':True,'TimeToEmpty':48000,'UpdateTime':1000}
    def test_prefer_desktop(self):
        result=preferred_runtime(self.battery,self.local,self.props,1000)
        self.assertEqual(result['kind'],'upower');self.assertEqual(result['seconds_to_empty'],48000)
    def test_zero_stale_charging_or_multi_battery_fallback(self):
        for props in (dict(self.props,TimeToEmpty=0),dict(self.props,UpdateTime=500),dict(self.props,State=1),{}):
            self.assertNotEqual(preferred_runtime(self.battery,self.local,props,1000).get('kind'),'upower')
        self.assertNotEqual(preferred_runtime(dict(self.battery,battery_count=2),self.local,self.props,1000).get('kind'),'upower')
        self.assertIsNone(preferred_runtime(dict(self.battery,online=1),self.local,self.props,1000))
if __name__=='__main__':unittest.main()
