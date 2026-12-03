# -*- coding: utf-8 -*-
"""A printer that was offline must be detected again as soon as it answers sysUpTime.

Regression: after a failed probe the version cache stored ``None`` for the whole backoff
delay (up to 300 s). The liveness GET cleared the backoff table but not that negative entry,
so the next detection still returned ``None`` and the printer looked offline for minutes.
"""
import unittest
from unittest import mock

import core.snmp.protocol as proto

IP = "192.0.2.77"
COMMUNITY = "public"


class NegativeCacheRecoveryTests(unittest.TestCase):
    def setUp(self):
        proto._OFFLINE_BACKOFF.clear()
        proto._SNMP_VERSION_CACHE.clear()
        proto._PROBE_INFLIGHT.clear()

    def tearDown(self):
        proto._OFFLINE_BACKOFF.clear()
        proto._SNMP_VERSION_CACHE.clear()
        proto._PROBE_INFLIGHT.clear()

    def _fail_once(self):
        """Simulate a failed full probe: backoff recorded and a negative version entry stored."""
        delay = proto._record_probe_failure(IP, COMMUNITY)
        proto._set_cached_version(IP, COMMUNITY, None, delay)
        found, version = proto._get_cached_version(IP, COMMUNITY)
        self.assertTrue(found)
        self.assertIsNone(version)
        return delay

    def test_negative_entry_is_removed_when_liveness_answers(self):
        self._fail_once()
        key = proto._version_cache_key(IP, COMMUNITY)
        # Make the next liveness slot due (last liveness was just now).
        proto._OFFLINE_BACKOFF[key]["last_liveness_at"] -= proto._OFFLINE_LIVENESS_INTERVAL + 1

        def fake_get(host, oid, *args, **kwargs):
            return "12345" if oid == proto._OFFLINE_LIVENESS_OID else None

        with mock.patch.object(proto, "snmp_get", side_effect=fake_get):
            self.assertTrue(proto._probe_liveness(IP, COMMUNITY))
            proto._clear_probe_failure(IP, COMMUNITY)

        found, version = proto._get_cached_version(IP, COMMUNITY)
        self.assertFalse(found, "negative version entry must not survive a successful liveness GET")

    def test_positive_version_is_kept(self):
        proto._set_cached_version(IP, COMMUNITY, 2, proto._POSITIVE_CACHE_TTL)
        proto._clear_probe_failure(IP, COMMUNITY)
        found, version = proto._get_cached_version(IP, COMMUNITY)
        self.assertTrue(found)
        self.assertEqual(version, 2)

    def test_recovered_printer_is_detected_without_waiting_out_the_ttl(self):
        self._fail_once()
        key = proto._version_cache_key(IP, COMMUNITY)
        proto._OFFLINE_BACKOFF[key]["last_liveness_at"] -= proto._OFFLINE_LIVENESS_INTERVAL + 1
        proto._OFFLINE_BACKOFF[key]["next_probe_at"] -= proto._OFFLINE_LIVENESS_INTERVAL + 1

        def fake_get(host, oid, *args, **kwargs):
            # sysUpTime answers on v2c; the full probe reads sysDescr the same way.
            if args and args[-1] == 2 or kwargs.get("version") == 2:
                return "answer"
            return None

        with mock.patch.object(proto, "snmp_get", side_effect=fake_get):
            detected = proto._detect_snmp_version(IP, COMMUNITY)

        self.assertIsNotNone(detected, "a printer that answers again must not stay offline")


if __name__ == "__main__":
    unittest.main()
