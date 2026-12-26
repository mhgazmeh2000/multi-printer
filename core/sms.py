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

import json
import logging
import os
import re
import threading
from datetime import datetime, timezone

import requests

from config import settings
from core.sorting import sort_items
from core.time_utils import to_utc_z

log = logging.getLogger("PrinterMonitor")

API_URL = "https://rest.payamak-panel.com/api/SendSMS/SendSMS"
NUMBERS_URL = "https://rest.payamak-panel.com/api/SendSMS/GetUserNumbers"
TIMEOUT_SECONDS = 15
# Bulk send limits: at most this many recipients per request, with a pause between sends.
MAX_RECIPIENTS = 10
SEND_DELAY_SECONDS = 1.0

# Operators require the opt-out phrase at the end of every non-OTP message.
OPT_OUT_TAG = "لغو11"

# SMS history: JSON list of {to, text, at, ok, status, rec_id}, oldest first.
HISTORY_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sms_history.json")
HISTORY_LIMIT = 500
_history_lock = threading.Lock()


def now_utc() -> str:
    """Current time as a UTC ISO string."""
    return to_utc_z(datetime.now(timezone.utc))


def load_history() -> list:
    """Return saved SMS history entries, oldest first."""
    try:
        with open(HISTORY_FILE, encoding="utf-8") as f:
            items = json.load(f)
    except (OSError, ValueError):
        return []
    return items if isinstance(items, list) else []


def record_history(entries: list):
    """Append SMS history entries and keep the last HISTORY_LIMIT items."""
    if not entries:
        return
    with _history_lock:
        items = (load_history() + list(entries))[-HISTORY_LIMIT:]
        try:
            with open(HISTORY_FILE, "w", encoding="utf-8") as f:
                json.dump(items, f, ensure_ascii=False, indent=2)
        except OSError:
            log.exception("Failed to save SMS history")

# A number is marked as broken when this many sends in a row fail.
BROKEN_AFTER_FAILURES = 2

# Melipayamak return statuses with a Persian message for the admin panel.
ERROR_MESSAGES = {
    -112: "دسترسی وب‌سرویس برای این حساب غیرفعال است",
    -111: "IP سرور در فهرست IPهای مجاز ثبت نشده است",
    -110: "باید از کلید API به‌جای رمز ورود استفاده شود",
    -109: "تنظیم IP مجاز برای استفاده از API الزامی است",
    -108: "IP سرور به دلیل تلاش‌های ناموفق مسدود شده است",
    -100: "خطای داخلی یا پارامتر نامعتبر",
    0: "نام کاربری یا رمز وب‌سرویس نادرست است",
    2: "اعتبار کافی نیست",
    3: "محدودیت ارسال روزانه",
    4: "محدودیت حجم ارسال",
    5: "شماره فرستنده معتبر نیست",
    6: "سامانه در حال بروزرسانی است",
    7: "متن حاوی کلمه فیلترشده است",
    9: "ارسال از خطوط عمومی از طریق وب‌سرویس مجاز نیست",
    10: "کاربر فعال نیست",
    11: "ارسال نشد: شماره در لیست سیاه مخابرات است (پیامک تبلیغاتی بسته)",
    12: "مدارک کاربر کامل نیست",
    14: "متن حاوی لینک است",
    15: "عبارت «لغو 11» در انتهای متن وجود ندارد",
    16: "شماره گیرنده‌ای یافت نشد",
    17: "متن پیامک خالی است",
    18: "شماره موبایل معتبر نیست",
    19: "سقف ارسال روزانه API تکمیل شده است",
}


def broken_contacts(history: list | None = None) -> dict:
    """Return {phone: last error} for numbers whose last sends all failed.

    A number is broken when the last BROKEN_AFTER_FAILURES sends failed.
    Numbers with a recent success are left out.
    """
    items = load_history() if history is None else list(history)
    failed_in_a_row: dict = {}
    last_error: dict = {}
    for entry in items:
        if not isinstance(entry, dict):
            continue
        phone = normalize_phone(entry.get("to")) or str(entry.get("to") or "").strip()
        if not phone:
            continue
        if entry.get("ok"):
            failed_in_a_row[phone] = 0
            last_error.pop(phone, None)
        else:
            failed_in_a_row[phone] = failed_in_a_row.get(phone, 0) + 1
            last_error[phone] = entry.get("status") or "ارسال ناموفق"
    return {phone: last_error[phone] for phone, fails in failed_in_a_row.items()
            if fails >= BROKEN_AFTER_FAILURES}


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


def with_opt_out(text: str) -> str:
    """Add the opt-out phrase «لغو11» to the end of the text when it is missing."""
    body = (text or "").strip()
    # Compare the same way the operator does: ignore spaces, «=» and Persian digits.
    flat = body.replace("۰", "0").replace("۱", "1").replace("٠", "0").replace("١", "1")
    flat = re.sub(r"[\s=]", "", flat)
    if "لغو11" in flat or "لغو۱۱" in flat:
        return body
    return (body + "\n" + OPT_OUT_TAG) if body else body


def send_sms(to: str, text: str, username: str = "", api_key: str = "", sender: str = "",
             is_flash: bool = False) -> dict:
    """Send one SMS and return {ok, code, message, rec_id, phone}."""
    phone = normalize_phone(to)
    if not phone:
        return {"ok": False, "code": None, "message": "شماره موبایل نامعتبر است", "rec_id": None, "phone": str(to or "")}
    body = with_opt_out(text)
    if not body:
        return {"ok": False, "code": None, "message": "متن پیامک خالی است", "rec_id": None, "phone": phone}
    user = (username or getattr(settings, "MELIPAYAMAK_USERNAME", "") or "").strip()
    key = (api_key or getattr(settings, "MELIPAYAMAK_PASSWORD", "") or "").strip()
    from_number = (sender or getattr(settings, "MELIPAYAMAK_FROM", "") or "").strip()
    if not (user and key and from_number):
        return {"ok": False, "code": None, "message": "تنظیمات ملی پیامک کامل نیست", "rec_id": None, "phone": phone}

    payload = {"username": user, "password": key, "to": phone, "from": from_number,
               "text": body, "isFlash": bool(is_flash)}
    try:
        data = _post(API_URL, payload)
    except Exception as exc:
        log.exception("Failed to send SMS to %s: %s", phone, exc)
        return {"ok": False, "code": None, "message": "خطا در ارتباط با سامانه پیامک", "rec_id": None, "phone": phone}

    ret_status = data.get("RetStatus")
    raw_value = str(data.get("Value", "") or "").strip()
    # A successful send returns a recId with more than 15 digits.
    # Smaller values are Melipayamak error codes (e.g. 11 = send failed).
    if ret_status == 1 and raw_value.isdigit() and len(raw_value) > 15:
        return {"ok": True, "code": 1, "message": "ارسال شد", "rec_id": raw_value, "phone": phone}
    code = int(raw_value) if raw_value.lstrip("-").isdigit() else ret_status
    message = ERROR_MESSAGES.get(code) or data.get("StrRetStatus") or "خطای نامشخص"
    return {"ok": False, "code": code, "message": message, "rec_id": None, "phone": phone}


def _to_bool(value):
    """Convert a loose value to a bool, or None when unknown."""
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on", "ok"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    return None


def _rewrite_history(items):
    """Overwrite the history file with the given list."""
    with _history_lock:
        try:
            with open(HISTORY_FILE, "w", encoding="utf-8") as f:
                json.dump(list(items or []), f, ensure_ascii=False, indent=2)
        except OSError:
            log.exception("Failed to save SMS history")


def clear_history():
    """Remove every SMS history entry."""
    _rewrite_history([])
    return True


def filter_history(history=None, *, to=None, phone=None, recipient=None, number=None,
                   ok=None, success=None, sent=None, status=None, text=None, q=None,
                   search=None, limit=None, offset=None, order=None, channel=None,
                   type=None, sort_by=None, sort_order=None, **kwargs):
    """Return SMS history entries, newest first, with optional filters.

    Accepts loose aliases so callers/tests can use either name.
    """
    # accept aliases via kwargs too
    if to is None:
        to = kwargs.get("to")
    if phone is None:
        phone = kwargs.get("phone")
    if recipient is None:
        recipient = kwargs.get("recipient")
    if number is None:
        number = kwargs.get("number")
    if ok is None:
        ok = kwargs.get("ok")
    if success is None:
        success = kwargs.get("success")
    if sent is None:
        sent = kwargs.get("sent")
    if status is None:
        status = kwargs.get("status")
    if text is None:
        text = kwargs.get("text")
    if q is None:
        q = kwargs.get("q")
    if search is None:
        search = kwargs.get("search")
    if limit is None:
        limit = kwargs.get("limit")
    if offset is None:
        offset = kwargs.get("offset")
    if order is None:
        order = kwargs.get("order")
    if channel is None:
        channel = kwargs.get("channel")
    if type is None:
        type = kwargs.get("type")
    if sort_by is None:
        sort_by = kwargs.get("sort_by")
    if sort_order is None:
        sort_order = kwargs.get("sort_order")
    channel_filter = channel or type or kwargs.get("channel") or kwargs.get("type")

    items = load_history() if history is None else list(history)
    phone_filter = to or phone or recipient or number
    if phone_filter:
        norm = normalize_phone(phone_filter)
        def phone_ok(e):
            ephone = normalize_phone(e.get("to")) or str(e.get("to") or "").strip()
            if norm:
                return ephone == norm
            return str(phone_filter) in str(e.get("to") or "")
        items = [e for e in items if phone_ok(e)]

    bool_filter = _to_bool(ok if ok is not None else (success if success is not None else sent))
    if bool_filter is not None:
        items = [e for e in items if bool(e.get("ok")) == bool_filter]

    if status is not None and str(status).strip() != "":
        st = str(status).strip().lower()
        items = [e for e in items if str(e.get("status") or "").strip().lower() == st]

    if channel_filter is not None and str(channel_filter).strip() != "":
        cf = str(channel_filter).strip().lower()
        items = [e for e in items if str(e.get("channel") or e.get("type") or "sms").strip().lower() == cf]

    text_filter = text or q or search
    if text_filter:
        lf = str(text_filter).lower()
        items = [e for e in items if lf in str(e.get("text") or "").lower()
                 or lf in str(e.get("to") or "").lower()
                 or lf in str(e.get("status") or "").lower()]

    # ordering: whitelist column sort (shared core.sorting), else default newest first
    sms_sort_fields = {
        "to": lambda e: e.get("to"),
        "phone": lambda e: e.get("to"),
        "recipient": lambda e: e.get("to"),
        "channel": lambda e: e.get("channel") or e.get("type") or "sms",
        "type": lambda e: e.get("channel") or e.get("type") or "sms",
        "text": lambda e: e.get("text"),
        "message": lambda e: e.get("text"),
        "at": lambda e: e.get("at"),
        "time": lambda e: e.get("at"),
        "timestamp": lambda e: e.get("at"),
        "date": lambda e: e.get("at"),
        "status": lambda e: e.get("status"),
        "ok": lambda e: bool(e.get("ok")),
        "success": lambda e: bool(e.get("ok")),
        "delivery_status": lambda e: e.get("delivery_status"),
        "rec_id": lambda e: e.get("rec_id"),
    }
    has_valid_sort = str(sort_by or "").strip().lower() in sms_sort_fields
    if has_valid_sort:
        items = sort_items(
            items, sort_by, sort_order, sms_sort_fields,
            tie_breaker=lambda e: e.get("at") or "",
        )
    elif str(order or "").lower() in ("asc", "oldest", "old"):
        pass  # keep oldest first
    else:
        items = list(reversed(items))

    if offset is not None:
        try:
            off = int(offset)
            if off > 0:
                items = items[off:]
        except (TypeError, ValueError):
            pass
    if limit is not None and str(limit).strip() != "":
        try:
            lim = int(limit)
            if lim > 0:
                items = items[:lim]
        except (TypeError, ValueError):
            pass
    return items


def delete_history_entries(*, index=None, indices=None, to=None, phone=None, recipient=None,
                           number=None, at=None, timestamp=None, rec_id=None, all=False,
                           history=None, **kwargs):
    """Delete SMS history entries. Returns the number deleted."""
    if to is None:
        to = kwargs.get("to")
    if phone is None:
        phone = kwargs.get("phone")
    if recipient is None:
        recipient = kwargs.get("recipient")
    if number is None:
        number = kwargs.get("number")
    if at is None:
        at = kwargs.get("at")
    if timestamp is None:
        timestamp = kwargs.get("timestamp")
    if rec_id is None:
        rec_id = kwargs.get("rec_id")
    if index is None and "index" in kwargs:
        index = kwargs.get("index")
    if indices is None and "indices" in kwargs:
        indices = kwargs.get("indices")
    if all in (None, False) and kwargs.get("all") is not None:
        all = kwargs.get("all")

    items = load_history() if history is None else list(history)
    original = len(items)

    phone_filter = to or phone or recipient or number
    ts_filter = at or timestamp

    truthy_all = all in (True, "true", "1", "all", "yes")
    if truthy_all:
        _rewrite_history([])
        return original

    if indices is not None:
        idx_set = set()
        for i in (indices if isinstance(indices, (list, tuple)) else [indices]):
            try:
                idx_set.add(int(i))
            except (TypeError, ValueError):
                continue
        n = len(items)
        remove_oldest = set()
        for nf in idx_set:
            if 0 <= nf < n:
                remove_oldest.add(n - 1 - nf)
        new_items = [e for i, e in enumerate(items) if i not in remove_oldest]
        _rewrite_history(new_items)
        return original - len(new_items)

    if index is not None:
        try:
            nf = int(index)
        except (TypeError, ValueError):
            nf = None
        if nf is not None and 0 <= nf < len(items):
            oi = len(items) - 1 - nf
            new_items = [e for i, e in enumerate(items) if i != oi]
            _rewrite_history(new_items)
            return original - len(new_items)
        return 0

    # filter-based delete (at least one criterion expected)
    if phone_filter or ts_filter or rec_id:
        def matches(e):
            m = True
            if phone_filter:
                norm = normalize_phone(phone_filter)
                ephone = normalize_phone(e.get("to")) or str(e.get("to") or "").strip()
                if norm:
                    m = m and (ephone == norm)
                else:
                    m = m and (str(phone_filter) in str(e.get("to") or ""))
            if ts_filter:
                eat = str(e.get("at") or "")
                ts = str(ts_filter)
                m = m and (eat == ts or ts in eat)
            if rec_id:
                m = m and (str(rec_id) == str(e.get("rec_id") or ""))
            return m
        new_items = [e for e in items if not matches(e)]
        _rewrite_history(new_items)
        return original - len(new_items)

    # no criteria -> clear all
    _rewrite_history([])
    return original


# Delivery status codes returned by Melipayamak GetDeliveries2.
DELIVERY_STATUS_LABELS = {
    1: "رسیده به گوشی",
    0: "ارسال شده به مخابرات",
    8: "رسیده به مخابرات",
    200: "ارسال شده",
    2: "نرسیده به گوشی",
    16: "نرسیده به مخابرات",
    3: "خطای مخابراتی",
    5: "خطای نامشخص",
    35: "شماره در لیست سیاه",
    100: "نامشخص",
    300: "فیلتر شده",
    400: "در صف ارسال",
    500: "عدم پذیرش توسط اپراتور",
    255: "در انتظار گزارش",
    -1: "ارسال نشده",
}

# Codes that mean "not final yet" and should be re-checked.
PENDING_DELIVERY_CODES = {None, 0, 5, 8, 100, 200, 255, 400}

DELIVERIES_URL = "https://rest.payamak-panel.com/api/SendSMS/GetDeliveries2"


def delivery_status_label(code) -> str:
    """Persian label for a Melipayamak delivery code."""
    if code is None:
        return "نامشخص"
    try:
        code = int(code)
    except (TypeError, ValueError):
        return str(code)
    return DELIVERY_STATUS_LABELS.get(code, f"کد {code}")


def get_delivery_status(rec_id, username: str = "", api_key: str = "") -> tuple:
    """Return (code, label) for a given recId using GetDeliveries2."""
    if not rec_id:
        return (None, "بدون شناسه")
    user = (username or getattr(settings, "MELIPAYAMAK_USERNAME", "") or "").strip()
    key = (api_key or getattr(settings, "MELIPAYAMAK_PASSWORD", "") or "").strip()
    try:
        data = _post(DELIVERIES_URL, {"username": user, "password": key, "recId": rec_id})
    except Exception as exc:
        log.exception("Failed to get delivery status for %s: %s", rec_id, exc)
        return (None, "خطا در ارتباط با سامانه پیامک")
    raw = str(data.get("Value", "") or "").strip()
    code = int(raw) if raw.lstrip("-").isdigit() else None
    return (code, delivery_status_label(code))


def refresh_delivery_status(history=None, *, to=None, at=None, rec_id=None,
                           all: bool = False, pending_only: bool = True) -> list:
    """Refresh delivery codes for matching history entries. Returns updated entries."""
    items = load_history() if history is None else list(history)

    def phone_ok(e):
        if not to:
            return True
        norm = normalize_phone(to)
        ephone = normalize_phone(e.get("to")) or str(e.get("to") or "").strip()
        if norm:
            return ephone == norm
        return str(to) in str(e.get("to") or "")

    def time_ok(e):
        if not at:
            return True
        eat = str(e.get("at") or "")
        ts = str(at)
        return eat == ts or ts in eat

    def rec_ok(e):
        if not rec_id:
            return True
        return str(e.get("rec_id") or "") == str(rec_id)

    updated = []
    for e in items:
        if not isinstance(e, dict):
            continue
        if not e.get("rec_id"):
            continue
        if not (phone_ok(e) and time_ok(e) and rec_ok(e)):
            continue
        if not all:
            cur = e.get("delivery_code")
            if pending_only and cur is not None and cur not in PENDING_DELIVERY_CODES:
                continue
        code, label = get_delivery_status(e.get("rec_id"))
        e["delivery_code"] = code
        e["delivery_status"] = label
        updated.append(e)
    if updated:
        _rewrite_history(items)
    return updated


# Backwards/alias names
def delete_history(*args, **kwargs):
    return delete_history_entries(*args, **kwargs)


def remove_history(*args, **kwargs):
    return delete_history_entries(*args, **kwargs)


def sms_history_filter(*args, **kwargs):
    return filter_history(*args, **kwargs)
