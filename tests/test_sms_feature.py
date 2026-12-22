# =============================================================================
# @file:         tests/test_sms_feature.py
# @brief:        Tests for Melipayamak SMS sending and its admin API routes.
# @details:      Covers: phone normalization, send_sms payload and response mapping,
#                test-sms, sending to several numbers, and saved SMS contacts.
# @dependencies: internal: core.sms, web, config.settings, web.routes.users | external: flask
# @notes:        HTTP calls to Melipayamak and the config file path are patched.
# =============================================================================
"""Tests for the Melipayamak SMS feature."""

import json
import os
import tempfile
import unittest
from unittest import mock

from config import settings

_PATCHED = (
    "MELIPAYAMAK_USERNAME", "MELIPAYAMAK_PASSWORD", "MELIPAYAMAK_FROM",
    "CAPTCHA_ENABLED", "CAPTCHA_PROVIDER", "ALTCHA_ENABLED",
)


class SmsModuleTests(unittest.TestCase):
    """Unit tests for core.sms."""

    def test_normalize_phone_variants(self):
        """Iranian mobile numbers in common formats become 09xxxxxxxxx."""
        from core.sms import normalize_phone
        self.assertEqual(normalize_phone("0912 345 6789"), "09123456789")
        self.assertEqual(normalize_phone("+989123456789"), "09123456789")
        self.assertEqual(normalize_phone("00989123456789"), "09123456789")
        self.assertEqual(normalize_phone("9123456789"), "09123456789")
        self.assertIsNone(normalize_phone("12345"))
        self.assertIsNone(normalize_phone(""))
        self.assertIsNone(normalize_phone(None))

    def test_send_sms_success_uses_rest_endpoint(self):
        """A RetStatus=1 answer is reported as success and the payload is correct."""
        from core import sms
        response = mock.Mock()
        response.json.return_value = {"Value": "123456", "RetStatus": 1, "StrRetStatus": "Ok"}
        with mock.patch.multiple(settings, MELIPAYAMAK_USERNAME="user1",
                                 MELIPAYAMAK_PASSWORD="key1", MELIPAYAMAK_FROM="5000123"):
            with mock.patch.object(sms.requests, "post", return_value=response) as post:
                result = sms.send_sms("+989121234567", "متن تست")
        self.assertTrue(result["ok"])
        self.assertEqual(result["rec_id"], "123456")
        url = post.call_args.args[0]
        payload = post.call_args.kwargs["data"]
        self.assertEqual(url, "https://rest.payamak-panel.com/api/SendSMS/SendSMS")
        self.assertEqual(payload["to"], "09121234567")
        self.assertEqual(payload["from"], "5000123")
        self.assertEqual(payload["username"], "user1")
        self.assertEqual(payload["password"], "key1")
        self.assertEqual(payload["text"], "متن تست")

    def test_send_sms_maps_error_status(self):
        """A non-1 RetStatus returns ok=False with a message."""
        from core import sms
        response = mock.Mock()
        response.json.return_value = {"Value": "", "RetStatus": 2, "StrRetStatus": "NoCredit"}
        with mock.patch.multiple(settings, MELIPAYAMAK_USERNAME="u",
                                 MELIPAYAMAK_PASSWORD="p", MELIPAYAMAK_FROM="5000"):
            with mock.patch.object(sms.requests, "post", return_value=response):
                result = sms.send_sms("09121234567", "تست")
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], 2)
        self.assertIn("اعتبار", result["message"])

    def test_send_sms_without_settings_fails(self):
        """Missing credentials fail before any HTTP call."""
        from core import sms
        with mock.patch.multiple(settings, MELIPAYAMAK_USERNAME="",
                                 MELIPAYAMAK_PASSWORD="", MELIPAYAMAK_FROM=""):
            with mock.patch.object(sms.requests, "post") as post:
                result = sms.send_sms("09121234567", "تست")
        self.assertFalse(result["ok"])
        post.assert_not_called()


class SmsApiTests(unittest.TestCase):
    """Exercise the SMS admin routes as an admin."""

    def setUp(self):
        """Create an isolated app, a temporary config file and an admin session."""
        from core.database import init_db
        from core.security_audit import init_security_audit
        from models import User
        from web import create_app
        from web.routes import users as users_routes

        self.tmp = tempfile.TemporaryDirectory()
        self.old_cwd = os.getcwd()
        os.chdir(self.tmp.name)
        init_db()
        init_security_audit()
        self.config_path = os.path.join(self.tmp.name, "system_config.json")
        self._patches = [mock.patch.object(settings, name, getattr(settings, name)) for name in _PATCHED]
        self._patches.append(mock.patch.object(users_routes, "_SYSTEM_CONFIG_FILE", self.config_path))
        for p in self._patches:
            p.start()
        self.app = create_app()
        self.app.config["WTF_CSRF_ENABLED"] = False
        self.client = self.app.test_client()
        import uuid
        suffix = uuid.uuid4().hex[:8]
        username = f"sms_admin_{suffix}"
        self.created_user = User.create(username=username, email=f"{username}@test.io", password="secret123",
                                        role="admin", is_verified=True)
        with mock.patch.object(settings, "CAPTCHA_ENABLED", False):
            resp = self.client.post("/login", data={"identifier": username, "password": "secret123"})
        self.assertEqual(resp.status_code, 302)

    def tearDown(self):
        """Delete the test admin, stop the patches and restore the working directory."""
        if getattr(self, "created_user", None) is not None:
            self.created_user.delete()
        for p in self._patches:
            p.stop()
        os.chdir(self.old_cwd)
        self.tmp.cleanup()

    def _write_config(self, data):
        """Write a system config file for the test."""
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump(data, f)

    def test_sms_settings_are_masked_and_saved(self):
        """The API key is masked on read and saved when posted."""
        resp = self.client.post("/api/system-settings", json={
            "MELIPAYAMAK_USERNAME": "user1",
            "MELIPAYAMAK_PASSWORD": "my-secret-key-1234",
            "MELIPAYAMAK_FROM": "5000123",
        })
        self.assertEqual(resp.status_code, 200)
        body = self.client.get("/api/system-settings").get_json()
        self.assertEqual(body["settings"]["MELIPAYAMAK_USERNAME"], "user1")
        self.assertEqual(body["settings"]["MELIPAYAMAK_FROM"], "5000123")
        self.assertNotIn("secret-key", body["settings"]["MELIPAYAMAK_PASSWORD"])
        with open(self.config_path, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved["MELIPAYAMAK_PASSWORD"], "my-secret-key-1234")

    def test_send_without_configuration_is_rejected(self):
        """Sending before configuring Melipayamak returns 400."""
        with mock.patch.multiple(settings, MELIPAYAMAK_USERNAME="",
                                 MELIPAYAMAK_PASSWORD="", MELIPAYAMAK_FROM=""):
            resp = self.client.post("/api/sms/send", json={"numbers": ["09121234567"], "text": "سلام"})
        self.assertEqual(resp.status_code, 400)

    def test_send_to_multiple_numbers(self):
        """Every number gets one result entry and duplicates are removed."""
        with mock.patch.multiple(settings, MELIPAYAMAK_USERNAME="u",
                                 MELIPAYAMAK_PASSWORD="p", MELIPAYAMAK_FROM="5000"):
            with mock.patch("core.sms.send_sms",
                            return_value={"ok": True, "message": "ارسال شد", "rec_id": "1", "phone": "09121234567"}) as sender:
                resp = self.client.post("/api/sms/send", json={
                    "numbers": ["09121234567", "+989121234567", "bad"],
                    "text": "سلام",
                })
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertEqual(body["sent"], 1)
        self.assertEqual(body["rejected"], ["bad"])
        self.assertEqual(sender.call_count, 1)

    def test_test_sms_route(self):
        """The test route reports success and errors."""
        with mock.patch.multiple(settings, MELIPAYAMAK_USERNAME="u",
                                 MELIPAYAMAK_PASSWORD="p", MELIPAYAMAK_FROM="5000"):
            with mock.patch("core.sms.send_sms",
                            return_value={"ok": True, "message": "ارسال شد", "rec_id": "9", "phone": "09121234567"}):
                resp = self.client.post("/api/system-settings/test-sms", json={"to": "09121234567"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["status"], "ok")

    def test_contacts_are_saved_and_normalized(self):
        """Contacts are saved with normalized numbers; invalid numbers are rejected."""
        resp = self.client.post("/api/sms/contacts", json={"contacts": [
            {"name": "علی", "phone": "+989121234567"},
        ]})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["contacts"], [{"name": "علی", "phone": "09121234567"}])
        body = self.client.get("/api/sms/contacts").get_json()
        self.assertEqual(body["contacts"], [{"name": "علی", "phone": "09121234567"}])
        bad = self.client.post("/api/sms/contacts", json={"contacts": [{"name": "x", "phone": "123"}]})
        self.assertEqual(bad.status_code, 400)

    def test_users_page_renders_sms_modal(self):
        """The users page includes the SMS button and modal."""
        html = self.client.get("/users").get_data(as_text=True)
        self.assertIn("sms-send-modal", html)
        self.assertIn("MELIPAYAMAK_USERNAME", html)
        self.assertIn("loadSmsSenders", html)

    def test_sms_senders_route(self):
        """The senders route returns the panel lines."""
        with mock.patch("core.sms.get_sender_numbers",
                        return_value={"ok": True, "message": "", "numbers": ["5000123", "30001234"]}):
            resp = self.client.post("/api/system-settings/sms-senders", json={
                "username": "u", "api_key": "k", "from": ""})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["numbers"], ["5000123", "30001234"])

    def test_test_sms_uses_unsaved_form_values(self):
        """The test route accepts the credentials typed in the settings form."""
        from core import sms
        response = mock.Mock()
        response.json.return_value = {"Value": "55", "RetStatus": 1, "StrRetStatus": "Ok"}
        with mock.patch.multiple(settings, MELIPAYAMAK_USERNAME="",
                                 MELIPAYAMAK_PASSWORD="", MELIPAYAMAK_FROM=""):
            with mock.patch.object(sms.requests, "post", return_value=response) as post:
                resp = self.client.post("/api/system-settings/test-sms", json={
                    "to": "09121234567", "username": "u1", "api_key": "k1", "from": "5000"})
            payload = post.call_args.kwargs["data"]
            self.assertEqual(payload["username"], "u1")
            self.assertEqual(payload["from"], "5000")
            self.assertEqual(settings.MELIPAYAMAK_USERNAME, "")
        self.assertEqual(resp.status_code, 200)

    def test_get_sender_numbers_parses_values(self):
        """GetUserNumbers answers are parsed into a list of numbers."""
        from core import sms
        response = mock.Mock()
        response.json.return_value = {
            "MyBase": {"Value": "Ok", "RetStatus": 1, "StrRetStatus": "Ok"},
            "Data": [{"Number": "50004001021643"}],
        }
        with mock.patch.object(sms.requests, "post", return_value=response):
            result = sms.get_sender_numbers("u1", "k1")
        self.assertTrue(result["ok"])
        self.assertEqual(result["numbers"], ["50004001021643"])
        self.assertEqual(sms._parse_numbers([{"Number": "5000"}, {"Number": "5000"}, {"Number": "3000"}]), ["5000", "3000"])
        self.assertEqual(sms._parse_numbers(None), [])


if __name__ == "__main__":
    unittest.main()
