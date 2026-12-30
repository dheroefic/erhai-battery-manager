import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from temperature_alarm import DEFAULTS,classify,load,save,message,evaluate

class TemperatureAlarmTests(unittest.TestCase):
    def test_thresholds_and_hysteresis(self):
        self.assertEqual(classify(42,DEFAULTS),'high')
        self.assertEqual(classify(41,DEFAULTS,'high'),'high')
        self.assertEqual(classify(40,DEFAULTS,'high'),'normal')
        self.assertEqual(classify(5,DEFAULTS),'low')
        self.assertEqual(classify(6,DEFAULTS,'low'),'low')
        self.assertEqual(classify(7,DEFAULTS,'low'),'normal')
        self.assertIsNone(classify(None,DEFAULTS,'high'))
        self.assertEqual(classify(42,dict(DEFAULTS,enabled=False)),'disabled')
    def test_settings_roundtrip_and_invalid(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'alarms.json';self.assertEqual(load(p),DEFAULTS)
            conf={'enabled':True,'low':0,'high':40};save(conf,p);self.assertEqual(load(p),conf)
            with self.assertRaises(ValueError):save(dict(conf,high=100),p)
            p.write_text('invalid');self.assertFalse(load(p)['enabled'])
    def test_notify_once_rearm_only_after_recovery(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);calls=[];send=lambda *args:calls.append(args)
            row={'boot':'same','battery':{'battery_name':'BAT0','temp_c':42}}
            def sample(t):row['battery']['temp_c']=t;evaluate(row,p,p/'config.json',send,lambda *_:False)
            for t in (42,43,41,None,42,40,42,38,5,6,7,5):sample(t)
            self.assertEqual([x[0] for x in calls],['high','high','low','low'])
    def test_failed_delivery_backoff(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);calls=[];row={'boot':'same','battery':{'temp_c':42}}
            def fail(*args):calls.append(args);raise RuntimeError('no session')
            with self.assertRaises(RuntimeError):evaluate(row,p,p/'config.json',fail,lambda *_:False)
            evaluate(row,p,p/'config.json',fail,lambda *_:False)
            self.assertEqual(len(calls),1)
    def test_suppress_existing_guard_and_test_message(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);calls=[];row={'boot':'same','battery':{'temp_c':42}}
            evaluate(row,p,p/'config.json',lambda *args:calls.append(args),lambda *_:True,prompt=lambda *_:True)
            self.assertFalse(calls);self.assertIn('TEST',message('high',42,42,True)[0]);self.assertIn('no hardware changes',message('low',5,5,True)[1])
    def test_critical_notification_fallback(self):
        from temperature_alarm import alert_user
        with patch('temperature_alarm.show_prompt',side_effect=RuntimeError('compositor refused')) as popup, patch('temperature_alarm.notify',return_value=True) as notify:
            self.assertTrue(alert_user('high',42,42));popup.assert_called_once();notify.assert_called_once()
        with patch('temperature_alarm.show_prompt',return_value=True),patch('temperature_alarm.notify',side_effect=RuntimeError('no notifications')):
            self.assertTrue(alert_user('low',5,5))
        with patch('temperature_alarm.show_prompt',side_effect=RuntimeError('popup')),patch('temperature_alarm.notify',side_effect=RuntimeError('banner')):
            with self.assertRaisesRegex(RuntimeError,'popup; banner'):alert_user('high',42,42)
    def test_no_duplicate_when_disabled(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);c=p/'config.json';calls=[];row={'boot':'same','battery':{'temp_c':44}}
            save(dict(DEFAULTS,enabled=False),c)
            evaluate(row,p,c,lambda *a:calls.append(a),lambda *_:False)
            self.assertFalse(calls)

if __name__=='__main__':unittest.main()
