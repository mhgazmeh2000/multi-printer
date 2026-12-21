import unittest

from core.collectors import sensor


class SensorCollectorValidationTests(unittest.TestCase):
    def test_all_zero_poll_is_rejected(self):
        values = {"temp1": 0, "hum1": 0, "temp2": 0, "hum2": 0,
                  "temp1_status": 1, "hum1_status": 1, "temp2_status": 1, "hum2_status": 1}
        assert sensor._all_channels_zero(values)
        assert sensor._channel_value(values, "hum1", "humidity", True) == (None, "invalid")

    def test_one_zero_channel_only_is_not_an_all_zero_poll(self):
        values = {"temp1": 235, "hum1": 0, "temp2": 210, "hum2": 310}
        assert not sensor._all_channels_zero(values)

    def test_inactive_device_status_is_rejected(self):
        values = {"hum1": 0, "hum1_status": 0}
        assert sensor._channel_value(values, "hum1", "humidity", False) == (None, "invalid")

    def test_active_valid_channel_is_accepted(self):
        values = {"hum1": 270, "hum1_status": 1}
        assert sensor._channel_value(values, "hum1", "humidity", False) == (27.0, "ok")
