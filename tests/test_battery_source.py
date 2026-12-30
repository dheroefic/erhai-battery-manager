import tempfile,unittest
from pathlib import Path
from battery_source import sample_battery
class BatterySourceTests(unittest.TestCase):
    def put(self,root,name,fields):
        p=root/'sys/class/power_supply'/name;p.mkdir(parents=True,exist_ok=True)
        for k,v in fields.items():(p/k).write_text(str(v))
    def test_vanilla_power_only_discharge(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);self.put(p,'BAT0',{'type':'Battery','status':'Discharging','capacity':71,'power_now':12500000,'energy_full':45000000,'energy_full_design':50000000,'charge_control_end_threshold':80})
            self.put(p,'AC',{'type':'Mains','online':0})
            self.put(p,'mouse',{'type':'Battery','scope':'Device','capacity':50})
            b=sample_battery(p)
            self.assertEqual(b['battery_name'],'BAT0')
            self.assertEqual(b['battery_count'],1);self.assertFalse(b['erhai'])
            self.assertEqual(b['w'],-12.5);self.assertIsNone(b['a']);self.assertEqual(b['online'],0)
            self.assertEqual(b['health_pct'],90);self.assertEqual(b['health_source'],'full/design estimate')
            self.assertFalse(b['capabilities']['temperature']);self.assertFalse(b['capabilities']['cycle_count'])
            self.assertEqual(b['charge_limit_pct'],80)
    def test_vanilla_current_sign(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);self.put(p,'BAT1',{'type':'Battery','status':'Discharging','current_now':2000000,'voltage_now':4000000})
            b=sample_battery(p);self.assertEqual(b['a'],-2);self.assertEqual(b['w'],-8)
            self.put(p,'BAT1',{'status':'Full'})
            b=sample_battery(p);self.assertIsNone(b['a']);self.assertIsNone(b['w'])
    def test_erhai_preserves_signed_gauge_and_unknown(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);self.put(p,'erhai-adsp-bat',{'type':'Battery','status':'Discharging','current_now':-400000,'voltage_now':4000000,'capacity':50,'temp':330,'state_of_health':100,'cycle_count':1})
            self.put(p,'erhai-adsp-usb',{'online':1})
            b=sample_battery(p);self.assertTrue(b['erhai']);self.assertEqual(b['a'],-.4);self.assertEqual(b['w'],-1.6);self.assertEqual(b['health_pct'],100)
            self.assertEqual(b['health_source'],'state_of_health')
    def test_usb_protocol_reports_selected_type_not_driver_capabilities(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);name='ucsi-source-psy-test'
            self.put(p,name,{'type':'USB','online':1,'usb_type':'C [PD] PD_PPS'})
            self.assertEqual(sample_battery(p)['usb_protocol'],{'type':'USB PD','pps_advertised':None})
            self.put(p,name,{'usb_type':'C PD [PD_PPS]'})
            self.assertEqual(sample_battery(p)['usb_protocol'],{'type':'USB PD PPS','pps_advertised':True})
            self.put(p,name,{'online':0})
            self.assertEqual(sample_battery(p)['usb_protocol'],{'type':'Disconnected','pps_advertised':False})
    def test_no_battery(self):
        with tempfile.TemporaryDirectory() as d:
            b=sample_battery(Path(d));self.assertIsNone(b['pct']);self.assertFalse(b['capabilities']['battery']);self.assertIsNone(b['online'])
if __name__=='__main__':unittest.main()
