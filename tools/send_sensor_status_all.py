# -*- coding: utf-8 -*-
"""Send current sensor status to all saved SMS and email contacts."""
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from config import settings
from core.sensor_status import build_status_text
from core.sms import send_sms, record_history as record_sms_history, MAX_RECIPIENTS, SEND_DELAY_SECONDS
from core.email import send_email as send_email_mod
from utils import send_email as utils_send_email

# Read saved contacts from system_config.json (same as the app does).
cfg_path = os.path.join(ROOT, "system_config.json")
with open(cfg_path, encoding="utf-8") as f:
    cfg = json.load(f)

sms_contacts = cfg.get("SMS_CONTACTS") or []
email_contacts = cfg.get("EMAIL_CONTACTS") or []

text = build_status_text()
print("SENSOR_TEXT:", text)
print("SMS_CONTACTS:", len(sms_contacts))
print("EMAIL_CONTACTS:", len(email_contacts))

# --- SMS ---
sms_results = []
sms_history = []
for i, c in enumerate(sms_contacts):
    phone = c.get("phone")
    name = c.get("name") or ""
    if i:
        time.sleep(SEND_DELAY_SECONDS)
    r = send_sms(phone, text, is_flash=True)
    ok = bool(r.get("ok"))
    sms_results.append({"name": name, "phone": phone, "ok": ok,
                        "message": r.get("message"), "rec_id": r.get("rec_id")})
    sms_history.append({"to": r.get("phone") or phone, "text": text, "at": __import__("core.sms", fromlist=["now_utc"]).now_utc(),
                       "ok": ok, "status": r.get("message") or "", "rec_id": r.get("rec_id")})
record_sms_history(sms_history)

# --- Email ---
email_results = []
email_history = []
for i, c in enumerate(email_contacts):
    email = c.get("email")
    name = c.get("name") or ""
    if i:
        time.sleep(0.5)
    ok = bool(send_email_mod("وضعیت سنسور", email, text))
    email_results.append({"name": name, "email": email, "ok": ok,
                          "message": "ارسال شد" if ok else "ارسال نشد"})
    email_history.append({"to": email, "text": text, "at": __import__("core.sms", fromlist=["now_utc"]).now_utc(),
                         "ok": ok, "status": "ارسال شد" if ok else "ارسال نشد", "channel": "email"})
from core.sms import record_history as record_history2
record_history2(email_history)

report = {
    "sensor_text": text,
    "sms": {"total": len(sms_contacts), "sent": sum(1 for r in sms_results if r["ok"]),
            "failed": sum(1 for r in sms_results if not r["ok"]), "results": sms_results},
    "email": {"total": len(email_contacts), "sent": sum(1 for r in email_results if r["ok"]),
              "failed": sum(1 for r in email_results if not r["ok"]), "results": email_results},
}
print("REPORT_JSON_START")
print(json.dumps(report, ensure_ascii=False, indent=2))
print("REPORT_JSON_END")
