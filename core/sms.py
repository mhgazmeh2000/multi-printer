# =============================================================================
# @file:         core/sms.py
# @brief:        Send SMS through the Melipayamak REST web service.
# @details:      Main API: normalize_phone(), is_configured(), get_sender_numbers(),
#                send_sms(). Credentials default to config.settings values
#                (MELIPAYAMAK_USERNAME, MELIPAYAMAK_PASSWORD, MELIPAYAMAK_FROM).
# @dependencies: internal: config.settings | external: requests
# =============================================================================

"""Melipayamak SMS sender."""

from __future__ import annotations

import logging
import re

import requests

from config import settings

log = logging.getLogger("PrinterMonitor")

API_URL = "https://rest.payamak-panel.com/api/SendSMS/SendSMS"
NUMBERS_URL = "https://rest.payamak-panel.com/api/SendSMS/GetUserNumbers"
TIMEOUT_SECONDS = 15

# Melipayamak return statuses with a Persian message for the admin panel.
ERROR_MESSAGES = {
    0: "نام کاربری یا رمز وب‌سرویس نادرست است",
    2: "اعتبار کافی نیست",
    3: "محدودیت ارسال روزانه",
    4: "محدودیت حجم ارسال",
    5: "شماره فرستنده معتبر نیست",
    6: "سامانه در حال بروزرسانی است",
    7: "متن حاوی کلمه فیلترشده است",
    9: "ارسال از خطوط عمومی از طریق وب‌سرویس مجاز نیست",
    10: "کاربر فعال نیست",
    11: "پیامک ارسال نشد",
    12: "مدارک کاربر کامل نیست",
    -100: "خطای داخلی یا پارامتر نامعتبر",
    -110: "باید از کلید API به‌جای رمز ورود استفاده شود",
}


def normalize_phone(number) -> str | None:
    """Return an Iranian mobile number as 09xxxxxxxxx, or None when invalid."""
    if number is None:
        return None
    text = re.sub(r"[\s\-()]", "", str(number))
    text = text.replace("+", "")
    if text.startswith("0098"):
        text = text[4:]
    elif text.startswith("98"):
        text = text[2:]
    if text.startswith("9"):
        text = "0" + text
    return text if re.fullmatch(r"09\d{9}", text) else None


def is_configured() -> bool:
    """Return True when username, API key and sender number are set."""
    return all((getattr(settings, name, "") or "").strip() for name in
               ("MELIPAYAMAK_USERNAME", "MELIPAYAMAK_PASSWORD", "MELIPAYAMAK_FROM"))


def _post(url: str, payload: dict) -> dict:
    """POST to Melipayamak and return the parsed JSON answer."""
    response = requests.post(url, data=payload, timeout=TIMEOUT_SECONDS)
    response.raise_for_status()
    return response.json()


def _parse_numbers(items) -> list:
    """Turn the Data field of GetUserNumbers ([{Number: ...}]) into a list of numbers."""
    if not isinstance(items, (list, tuple)):
        return []
    numbers = []
    for item in items:
        text = str(item.get("Number", "") if isinstance(item, dict) else item or "").strip()
        if text and text not in numbers:
            numbers.append(text)
    return numbers


def get_sender_numbers(username: str = "", api_key: str = "") -> dict:
    """Return the sender numbers (lines) allowed for this panel account."""
    user = (username or getattr(settings, "MELIPAYAMAK_USERNAME", "") or "").strip()
    key = (api_key or getattr(settings, "MELIPAYAMAK_PASSWORD", "") or "").strip()
    if not user or not key:
        return {"ok": False, "message": "نام کاربری و کلید API را وارد کنید", "numbers": []}
    try:
        data = _post(NUMBERS_URL, {"username": user, "password": key})
    except Exception as exc:
        log.exception("Failed to get Melipayamak sender numbers: %s", exc)
        return {"ok": False, "message": "خطا در ارتباط با سامانه پیامک", "numbers": []}
    base = data.get("MyBase") if isinstance(data.get("MyBase"), dict) else data
    if base.get("RetStatus") == 1:
        numbers = _parse_numbers(data.get("Data"))
        if numbers:
            return {"ok": True, "message": "", "numbers": numbers}
        return {"ok": False, "message": "شماره فرستنده‌ای در پنل ثبت نشده است", "numbers": []}
    message = ERROR_MESSAGES.get(base.get("RetStatus")) or base.get("StrRetStatus") or "خطای نامشخص"
    return {"ok": False, "message": message, "numbers": []}


def send_sms(to: str, text: str, username: str = "", api_key: str = "", sender: str = "") -> dict:
    """Send one SMS and return {ok, code, message, rec_id, phone}."""
    phone = normalize_phone(to)
    if not phone:
        return {"ok": False, "code": None, "message": "شماره موبایل نامعتبر است", "rec_id": None, "phone": str(to or "")}
    body = (text or "").strip()
    if not body:
        return {"ok": False, "code": None, "message": "متن پیامک خالی است", "rec_id": None, "phone": phone}
    user = (username or getattr(settings, "MELIPAYAMAK_USERNAME", "") or "").strip()
    key = (api_key or getattr(settings, "MELIPAYAMAK_PASSWORD", "") or "").strip()
    from_number = (sender or getattr(settings, "MELIPAYAMAK_FROM", "") or "").strip()
    if not (user and key and from_number):
        return {"ok": False, "code": None, "message": "تنظیمات ملی پیامک کامل نیست", "rec_id": None, "phone": phone}

    payload = {"username": user, "password": key, "to": phone, "from": from_number,
               "text": body, "isFlash": False}
    try:
        data = _post(API_URL, payload)
    except Exception as exc:
        log.exception("Failed to send SMS to %s: %s", phone, exc)
        return {"ok": False, "code": None, "message": "خطا در ارتباط با سامانه پیامک", "rec_id": None, "phone": phone}

    ret_status = data.get("RetStatus")
    if ret_status == 1:
        return {"ok": True, "code": 1, "message": "ارسال شد", "rec_id": str(data.get("Value", "")), "phone": phone}
    message = ERROR_MESSAGES.get(ret_status) or data.get("StrRetStatus") or "خطای نامشخص"
    return {"ok": False, "code": ret_status, "message": message, "rec_id": None, "phone": phone}
