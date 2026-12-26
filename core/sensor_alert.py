"""ارسال ایمیل/پیامک هشدار سنسور — تنظیمات سراسری و قالب‌های پیام."""

from __future__ import annotations

import json
import logging
import os
import re
import time
from datetime import datetime
from html import escape
from typing import Optional
from zoneinfo import ZoneInfo

from core.time_utils import DEFAULT_DISPLAY_TZ

log = logging.getLogger("PrinterMonitor")

CONFIG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "sensor_alert_config.json",
)
SYSTEM_CONFIG_PATH = os.path.join(os.path.dirname(CONFIG_PATH), "system_config.json")

# ─── Message templates (static text + dynamic placeholders) ──────────────────
# Only the placeholder names below are replaced at render time. Static text is
# kept verbatim, and the renderer never uses str.format(), so braces in user
# text cannot crash message generation.

TEMPLATE_FIELDS = ("sms_template", "email_subject_template", "email_body_template")

MAX_TEMPLATE_LENGTHS = {
    "sms_template": 1000,
    "email_subject_template": 300,
    "email_body_template": 10000,
}

DEFAULT_SMS_TEMPLATE = (
    "هشدار سنسور: {sensor_name} ({sensor_ip})\n"
    "زمان: {timestamp}\n"
    "{alerts}"
)

DEFAULT_EMAIL_SUBJECT_TEMPLATE = "🚨 هشدار سنسور {sensor_name} ({sensor_ip})"

DEFAULT_EMAIL_BODY_TEMPLATE = (
    "هشدار سنسور\n\n"
    "دستگاه: {sensor_name} ({sensor_ip})\n"
    "زمان: {timestamp}\n\n"
    "نوع هشدار: {alert_type} ({severity})\n"
    "مقدار: {sensor_value}{sensor_unit} (پورت {port})\n\n"
    "هشدارها:\n{alerts}\n\n"
    "این ایمیل به صورت خودکار ارسال شده است."
)

DEFAULT_TEMPLATES = {
    "sms_template": DEFAULT_SMS_TEMPLATE,
    "email_subject_template": DEFAULT_EMAIL_SUBJECT_TEMPLATE,
    "email_body_template": DEFAULT_EMAIL_BODY_TEMPLATE,
}

PLACEHOLDERS = [
    {"key": "sensor_name", "label": "نام سنسور", "example": "سنسور اتاق سرور"},
    {"key": "sensor_ip", "label": "آدرس IP سنسور", "example": "172.16.25.44"},
    {"key": "alert_type", "label": "نوع هشدار", "example": "دمای بحرانی"},
    {"key": "severity", "label": "شدت هشدار", "example": "critical"},
    {"key": "sensor_kind", "label": "نوع کمیت", "example": "temperature"},
    {"key": "sensor_value", "label": "مقدار اندازه‌گیری‌شده", "example": "41.0"},
    {"key": "sensor_unit", "label": "واحد اندازه‌گیری", "example": "°C"},
    {"key": "port", "label": "شماره پورت سنسور", "example": "1"},
    {"key": "timestamp", "label": "زمان وقوع", "example": "2026-01-01 12:00:00"},
    {"key": "alerts", "label": "فهرست کامل هشدارها", "example": "- دمای بحرانی: 41.0°C (پورت 1)"},
    {"key": "alert_count", "label": "تعداد هشدارها", "example": "1"},
]
PLACEHOLDER_KEYS = {item["key"] for item in PLACEHOLDERS}

_TOKEN_RE = re.compile(r"\{([^{}]*)\}")


def get_placeholders_info() -> list:
    """Return the UI guide list of supported dynamic placeholders."""
    return [dict(item) for item in PLACEHOLDERS]


def get_default_templates() -> dict:
    """Return a copy of the default template values."""
    return dict(DEFAULT_TEMPLATES)


def find_placeholders(template) -> list:
    """Return placeholder names found in a template (without braces)."""
    return [match.strip() for match in _TOKEN_RE.findall(str(template or ""))]


def invalid_placeholders(template) -> list:
    """Return the unknown placeholder names in a template."""
    return sorted({name for name in find_placeholders(template) if name not in PLACEHOLDER_KEYS})


def get_template(config: Optional[dict], field: str) -> str:
    """Return a valid template from config, falling back to the default."""
    value = (config or {}).get(field)
    if isinstance(value, str) and value.strip() and not invalid_placeholders(value):
        return value
    return DEFAULT_TEMPLATES[field]


def validate_template_values(data: dict, current: Optional[dict] = None) -> tuple:
    """Validate template fields from an API payload.

    Returns ``(values, errors, invalid)``. ``values`` contains only the fields
    that were supplied and passed validation. When ``current`` is given, an
    empty value keeps the current template so partial updates stay independent.
    """
    values, errors, invalid = {}, {}, {}
    for field in TEMPLATE_FIELDS:
        if field not in data or data[field] is None:
            continue
        value = str(data[field])
        if not value.strip():
            if current is not None and isinstance(current.get(field), str):
                value = current[field]
            else:
                errors[field] = "متن قالب نمی‌تواند خالی باشد"
                continue
        if len(value) > MAX_TEMPLATE_LENGTHS[field]:
            errors[field] = "طول متن بیش از حد مجاز است"
            continue
        if field == "email_subject_template" and ("\n" in value or "\r" in value):
            errors[field] = "عنوان ایمیل نباید خط جدید داشته باشد"
            continue
        bad = invalid_placeholders(value)
        if bad:
            errors[field] = "متغیر(های) نامعتبر: " + "، ".join("{%s}" % name for name in bad)
            invalid[field] = bad
            continue
        values[field] = value
    return values, errors, invalid


def render_template(template: str, context: dict) -> str:
    """Replace known ``{placeholder}`` tokens; unknown tokens stay untouched."""
    def _replace(match):
        name = match.group(1).strip()
        if name in context:
            value = context[name]
            return "" if value is None else str(value)
        return match.group(0)

    return _TOKEN_RE.sub(_replace, str(template or ""))


def build_alert_context(sensor_name: str, ip: str, triggered: list, now_str: str) -> dict:
    """Build the dynamic data model for one sensor alert event.

    ``triggered`` items are tuples: (severity, label, value, unit, port, kind).
    """
    primary_sev, primary_label, primary_value, primary_unit, primary_port, primary_kind = triggered[0]
    alert_lines = [
        "- %s: %s%s (پورت %s)" % (label, value, unit, port)
        for _, label, value, unit, port, _kind in triggered
    ]
    return {
        "sensor_name": sensor_name,
        "sensor_ip": ip,
        "alert_type": primary_label,
        "severity": primary_sev,
        "sensor_kind": primary_kind,
        "sensor_value": primary_value,
        "sensor_unit": primary_unit,
        "port": primary_port,
        "timestamp": now_str,
        "alerts": "\n".join(alert_lines),
        "alert_count": len(triggered),
    }


def build_email_html(rendered_body: str, severity: str = "warning") -> str:
    """Wrap the rendered plain-text body in safe, RTL HTML."""
    color = "#dc2626" if severity == "critical" else "#f59e0b"
    safe = escape(str(rendered_body or "")).replace("\r\n", "\n").replace("\n", "<br>\n")
    return "\n".join([
        '<div style="font-family:Arial,sans-serif;direction:rtl;text-align:right;max-width:600px;margin:0 auto">',
        f'<table style="width:100%;border-collapse:collapse;border-top:4px solid {color}">',
        f'<tr><td style="padding:12px;border:1px solid #ddd;line-height:1.8">{safe}</td></tr>',
        '</table></div>',
    ])


def sample_context() -> dict:
    """Return sample dynamic values for previews before a real alert occurs."""
    try:
        now_str = datetime.now(ZoneInfo(DEFAULT_DISPLAY_TZ)).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    triggered = [("critical", "دمای بحرانی", 41.0, "°C", 1, "temperature")]
    return build_alert_context("سنسور اتاق سرور", "172.16.25.44", triggered, now_str)


def render_alert_messages(config: Optional[dict], context: dict) -> dict:
    """Render both channels independently from the stored templates."""
    sms = render_template(get_template(config, "sms_template"), context)
    subject = render_template(get_template(config, "email_subject_template"), context)
    body = render_template(get_template(config, "email_body_template"), context)
    severity = str(context.get("severity") or "warning")
    return {
        "sms": sms,
        "email_subject": subject,
        "email_body": body,
        "email_html": build_email_html(body, severity),
    }


def render_alert_preview(templates: Optional[dict] = None) -> dict:
    """Render sample SMS/e-mail previews with optional unsaved templates."""
    cfg = load_config()
    if templates:
        cfg.update(templates)
    context = sample_context()
    rendered = render_alert_messages(cfg, context)
    rendered["sample_context"] = context
    return rendered


def _saved_sms_contacts() -> list:
    """Return the phone numbers saved in SMS_CONTACTS of system_config.json."""
    try:
        with open(SYSTEM_CONFIG_PATH, "r", encoding="utf-8") as f:
            contacts = (json.load(f) or {}).get("SMS_CONTACTS") or []
    except Exception:
        return []
    return [c.get("phone") for c in contacts if isinstance(c, dict) and c.get("phone")]


def _saved_email_contacts() -> list:
    """Return the e-mail addresses saved in EMAIL_CONTACTS of system_config.json."""
    try:
        with open(SYSTEM_CONFIG_PATH, "r", encoding="utf-8") as f:
            contacts = (json.load(f) or {}).get("EMAIL_CONTACTS") or []
    except Exception:
        return []
    emails = []
    for c in contacts:
        if isinstance(c, dict):
            email = (c.get("email") or "").strip()
        else:
            email = str(c or "").strip()
        if email and email not in emails:
            emails.append(email)
    return emails


_last_sent: dict[str, float] = {}
_pending: dict[str, tuple] = {}


def load_config() -> dict:
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            config = json.load(f)
    except Exception as e:
        log.warning("Could not load sensor alert config: %s", e)
        config = {"enabled": False}
    if not isinstance(config, dict):
        config = {"enabled": False}
    for field, default in DEFAULT_TEMPLATES.items():
        value = config.get(field)
        if not isinstance(value, str) or not value.strip() or invalid_placeholders(value):
            config[field] = default
    return config


def save_config(config: dict):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2, ensure_ascii=False)
    except Exception as e:
        log.exception("Error saving sensor alert config: %s", e)


def _in_time_range(
    start_hour: int,
    end_hour: int,
    tz_name: str = DEFAULT_DISPLAY_TZ,
    now_dt: Optional[datetime] = None,
) -> bool:
    """
    بررسی اینکه آیا زمان فعلی در بازه ساعات مجاز قرار دارد یا خیر (رفع TD-006).
    از منطقه زمانی مشخص‌شده (پیش‌فرض Asia/Tehran) استفاده می‌شود تا حتی در صورتی که
    سرور با منطقه زمانی UTC یا ساعت محلی متفاوتی اجرا شود، سنجش دقیق بماند.
    """
    if now_dt is None:
        try:
            now_dt = datetime.now(ZoneInfo(tz_name))
        except Exception:
            now_dt = datetime.now()
    elif now_dt.tzinfo is not None:
        try:
            now_dt = now_dt.astimezone(ZoneInfo(tz_name))
        except Exception:
            pass

    now_hour = now_dt.hour
    if start_hour <= end_hour:
        return start_hour <= now_hour < end_hour
    else:
        return now_hour >= start_hour or now_hour < end_hour


def _check_cooldown(key: str, cooldown_minutes: int) -> bool:
    last = _last_sent.get(key, 0)
    return (time.time() - last) >= cooldown_minutes * 60


def _mark_sent(key: str):
    _last_sent[key] = time.time()


NL = "\n"


def check_and_send_sensor_alert(ip: str, sensor_name: str, readings: list):
    from utils import send_email

    config = load_config()
    if not config.get("enabled"):
        return

    emails = []
    if config.get("email_enabled", True):
        saved_emails = _saved_email_contacts()
        if saved_emails:
            emails = list(saved_emails)
        else:
            emails = list(config.get("recipient_emails") or [])
            user_ids = config.get("user_ids") or []
            if user_ids:
                from models import User
                for uid in user_ids:
                    try:
                        u = User.get(int(uid))
                        if u and u.email and u.email not in emails:
                            emails.append(u.email)
                    except Exception:
                        pass
    from core.sms import normalize_phone
    sms_numbers = []
    if config.get("sms_enabled", True):
        for raw in _saved_sms_contacts():
            phone = normalize_phone(raw)
            if phone and phone not in sms_numbers:
                sms_numbers.append(phone)
    if not emails and not sms_numbers:
        return

    temp_warning = config.get("temp_warning", 30)
    temp_critical = config.get("temp_critical", 35)
    hum_warning_high = config.get("hum_warning_high", 70)
    hum_critical_high = config.get("hum_critical_high", 80)
    hum_warning_low = config.get("hum_warning_low", 20)
    cooldown = config.get("cooldown_minutes", 30)
    start_hour = config.get("start_hour", 0)
    end_hour = config.get("end_hour", 24)
    tz_name = config.get("timezone", DEFAULT_DISPLAY_TZ)

    if not _in_time_range(start_hour, end_hour, tz_name=tz_name):
        return

    triggered = []
    for r in readings:
        if r.get("status") != "active" or r.get("value") is None:
            continue
        kind = r.get("kind")
        value = float(r["value"])
        port = r.get("port", 1)
        unit = r.get("unit", "\u00b0C" if kind == "temperature" else "%")
        if kind == "temperature":
            if value >= temp_critical:
                triggered.append(("critical", "دمای بحرانی", value, unit, port, "temperature"))
            elif value >= temp_warning:
                triggered.append(("warning", "دمای بالا", value, unit, port, "temperature"))
        elif kind == "humidity":
            if value >= hum_critical_high:
                triggered.append(("critical", "رطوبت بحرانی بالا", value, unit, port, "humidity"))
            elif value >= hum_warning_high:
                triggered.append(("warning", "رطوبت بالا", value, unit, port, "humidity"))
            elif value <= hum_warning_low:
                triggered.append(("warning", "رطوبت پایین", value, unit, port, "humidity"))

    if not triggered:
        _pending.pop(ip, None)
        return

    # Send only after the same alerts appear in two consecutive polls.
    signature = tuple(sorted((label, str(port)) for _, label, _, _, port, _kind in triggered))
    if _pending.get(ip) != signature:
        _pending[ip] = signature
        return

    cooldown_key = "sensor_%s" % ip
    if not _check_cooldown(cooldown_key, cooldown):
        return

    try:
        now_str = datetime.now(ZoneInfo(tz_name)).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    severity = "critical" if any(t[0] == "critical" for t in triggered) else "warning"

    context = build_alert_context(sensor_name, ip, triggered, now_str)
    messages = render_alert_messages(config, context)
    subject = messages["email_subject"]
    text_body = messages["email_body"]
    html_body = messages["email_html"]

    email_ok = True
    try:
        for email in emails:
            email_sent = send_email(subject, email, text_body, html_body)
            try:
                from core import sms
                sms.record_history([{
                    "to": email, "text": subject, "at": sms.now_utc(), "ok": bool(email_sent),
                    "status": "ارسال شد" if email_sent else "ارسال انجام نشد", "rec_id": None,
                    "channel": "email", "delivery_status": "—",
                }])
            except Exception:
                pass
            if email_sent:
                log.info("Sensor alert email sent to %s: %s (%s)", email, sensor_name, ip)
            else:
                log.warning("Failed to send sensor alert email to %s", email)
    except Exception as e:
        log.exception("Error sending sensor alert emails: %s", e)
        email_ok = False

    sms_sent = False
    if sms_numbers:
        from core import sms
        sms_text = messages["sms"]
        try:
            for index, phone in enumerate(sms_numbers):
                if index:
                    time.sleep(sms.SEND_DELAY_SECONDS)
                result = sms.send_sms(phone, sms_text, is_flash=True)
                ok = bool(result.get("ok"))
                sms.record_history([{
                    "to": result.get("phone") or phone, "text": sms_text, "at": sms.now_utc(), "ok": ok,
                    "status": result.get("message") or "", "rec_id": result.get("rec_id"),
                    "channel": "sms", "delivery_code": None,
                    "delivery_status": ("در انتظار" if ok else (result.get("message") or "ناموفق")),
                }])
                if ok:
                    sms_sent = True
                    log.info("Sensor alert SMS sent to %s: %s (%s)", phone, sensor_name, ip)
                else:
                    log.warning("Failed to send sensor alert SMS to %s: %s", phone, result.get("message"))
        except Exception as e:
            log.exception("Error sending sensor alert SMS: %s", e)

    if email_ok or sms_sent:
        _mark_sent(cooldown_key)
        _pending.pop(ip, None)
