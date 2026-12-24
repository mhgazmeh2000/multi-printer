"""Real alert composition and delivery with mocked SMTP, never actual mail."""
from html import escape
import unittest
from unittest.mock import patch

from core import sensor_alert


class SensorAlertDeliveryTests(unittest.TestCase):
    def setUp(self):
        config = {'enabled': True, 'recipient_emails': ['ops@example.invalid'],
                  'user_ids': [], 'temp_warning': 30, 'temp_critical': 35,
                  'hum_warning_high': 70, 'hum_critical_high': 80,
                  'hum_warning_low': 20, 'cooldown_minutes': 30}
        for context in (patch.object(sensor_alert, 'load_config', return_value=config),
                        patch.object(sensor_alert, '_in_time_range', return_value=True),
                        patch.object(sensor_alert, '_last_sent', {}),
                        patch.object(sensor_alert, '_pending', {})):
            context.start()
            self.addCleanup(context.stop)
        mail_patch = patch('utils.send_email', return_value=True)
        self.send = mail_patch.start()
        self.addCleanup(mail_patch.stop)
        # Never touch the real saved contacts or the real SMS network in tests.
        contacts_patch = patch.object(sensor_alert, '_saved_sms_contacts', return_value=[])
        contacts_patch.start()
        self.addCleanup(contacts_patch.stop)
        email_contacts_patch = patch.object(sensor_alert, '_saved_email_contacts', return_value=[])
        email_contacts_patch.start()
        self.addCleanup(email_contacts_patch.stop)
        sms_patch = patch('core.sms.send_sms')
        self.sms_send = sms_patch.start()
        self.addCleanup(sms_patch.stop)

    def test_critical_temperature_renders_percent_css_and_sends_once(self):
        readings = [{'status': 'active', 'kind': 'temperature', 'value': 41, 'port': 1}]
        sensor_alert.check_and_send_sensor_alert('192.0.2.50', 'Server room', readings)
        self.send.assert_not_called()
        sensor_alert.check_and_send_sensor_alert('192.0.2.50', 'Server room', readings)
        self.send.assert_called_once()
        subject, recipient, text, html = self.send.call_args.args
        self.assertEqual(recipient, 'ops@example.invalid')
        self.assertIn('Server room', subject)
        self.assertIn('41.0', text)
        self.assertIn('width:100%;border-collapse', html)
        self.assertNotIn('100%%', html)
        self.assertIn('sensor_192.0.2.50', sensor_alert._last_sent)
        sensor_alert.check_and_send_sensor_alert('192.0.2.50', 'Server room', readings)
        self.send.assert_called_once()

    def test_humidity_and_all_external_html_values_are_escaped(self):
        name = '<img src=x onerror=alert(1)>'
        ip = '192.0.2.50<script>x</script>'
        unit = '%<b>unit</b>'
        port = '"><svg onload=x>'
        readings = [{'status': 'active', 'kind': 'humidity', 'value': 90,
                     'port': port, 'unit': unit}]
        sensor_alert.check_and_send_sensor_alert(ip, name, readings)
        sensor_alert.check_and_send_sensor_alert(ip, name, readings)
        _, _, text, html = self.send.call_args.args
        for value in (name, ip, unit, port):
            self.assertIn(escape(value), html)
            self.assertNotIn(value, html)
        self.assertIn(unit, text)
        self.assertIn('90.0', html)

    def test_disabled_or_normal_or_inactive_readings_send_nothing(self):
        sensor_alert.check_and_send_sensor_alert('192.0.2.1', 'Room', [
            {'status': 'active', 'kind': 'temperature', 'value': 20},
            {'status': 'inactive', 'kind': 'temperature', 'value': 99}])
        with patch.object(sensor_alert, 'load_config', return_value={'enabled': False}):
            sensor_alert.check_and_send_sensor_alert('192.0.2.1', 'Room', [])
        self.send.assert_not_called()
        self.assertEqual(sensor_alert._last_sent, {})

    def test_mail_exception_is_contained_and_not_marked_sent(self):
        self.send.side_effect = RuntimeError('mock transport failure')
        readings = [{'status': 'active', 'kind': 'temperature', 'value': 41}]
        with patch.object(sensor_alert.log, 'exception') as logged:
            sensor_alert.check_and_send_sensor_alert('192.0.2.1', 'Room', readings)
            sensor_alert.check_and_send_sensor_alert('192.0.2.1', 'Room', readings)
        logged.assert_called_once()
        self.assertEqual(sensor_alert._last_sent, {})

    def test_sms_alert_is_sent_to_saved_contacts_and_recorded(self):
        config = {'enabled': True, 'recipient_emails': [], 'user_ids': [],
                  'temp_warning': 30, 'temp_critical': 35, 'cooldown_minutes': 30}
        readings = [{'status': 'active', 'kind': 'temperature', 'value': 41, 'port': 1}]
        ok = {'ok': True, 'message': 'ارسال شد', 'rec_id': '5', 'phone': '09121234567'}
        with patch.object(sensor_alert, 'load_config', return_value=config):
            with patch.object(sensor_alert, '_saved_sms_contacts',
                              return_value=['+989121234567', '09121234567', 'bad']):
                with patch('core.sms.send_sms', return_value=ok) as sender:
                    with patch('core.sms.record_history') as history:
                        with patch('core.sms.now_utc', return_value='2026-01-01T00:00:00Z'):
                            with patch.object(sensor_alert, '_pending', {}), patch.object(sensor_alert, '_last_sent', {}):
                                sensor_alert.check_and_send_sensor_alert('192.0.2.9', 'Room', readings)
                                sender.assert_not_called()
                                sensor_alert.check_and_send_sensor_alert('192.0.2.9', 'Room', readings)
                                sensor_alert.check_and_send_sensor_alert('192.0.2.9', 'Room', readings)
        sender.assert_called_once()
        self.assertEqual(sender.call_args.args[0], '09121234567')
        self.assertIn('41.0', sender.call_args.args[1])
        history.assert_called_once()
        entry = history.call_args.args[0][0]
        self.assertEqual(entry['to'], '09121234567')
        self.assertTrue(entry['ok'])
        self.assertEqual(entry['at'], '2026-01-01T00:00:00Z')
        self.send.assert_not_called()
        with patch.object(sensor_alert, 'load_config', return_value={
                'enabled': True, 'sms_enabled': False}):
            with patch.object(sensor_alert, '_saved_sms_contacts', return_value=['09121234567']):
                with patch('core.sms.send_sms') as sender2, patch.object(sensor_alert, '_pending', {}), \
                        patch.object(sensor_alert, '_last_sent', {}):
                    sensor_alert.check_and_send_sensor_alert('192.0.2.9', 'Room', readings)
                    sensor_alert.check_and_send_sensor_alert('192.0.2.9', 'Room', readings)
        sender2.assert_not_called()

    def test_single_alert_poll_sends_nothing_until_next_poll_confirms(self):
        readings = [{'status': 'active', 'kind': 'humidity', 'value': 0, 'port': 1}]
        sensor_alert.check_and_send_sensor_alert('192.0.2.1', 'Room', readings)
        self.send.assert_not_called()
        sensor_alert.check_and_send_sensor_alert('192.0.2.1', 'Room', [
            {'status': 'active', 'kind': 'humidity', 'value': 30, 'port': 1}])
        sensor_alert.check_and_send_sensor_alert('192.0.2.1', 'Room', readings)
        self.send.assert_not_called()
