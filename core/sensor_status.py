# =============================================================================
# @file:         core/sensor_status.py
# @brief:        Build a short status text from the latest sensor readings.
# @details:      Main API: build_status_text(). Reads sensor_readings and formats
#                one line per port, with the current Jalali date and time.
# @dependencies: internal: core.database, core.store, core.time_utils
# @notes:        Used by the SMS send form (test tick) and by tools/ scripts.
# =============================================================================

"""Short status text of the room sensor, for SMS."""

from __future__ import annotations

import logging
from datetime import datetime

from core.database import db_connection

log = logging.getLogger("PrinterMonitor")

SENSOR_IP = "172.16.25.44"
SENSOR_NAME = "سنسور اتاق سرور"


def _jalali(gy: int, gm: int, gd: int):
    """Convert a Gregorian date to Jalali (year, month, day)."""
    g_d_m = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    gy2 = gy - 1600
    gm2 = gm - 1
    gd2 = gd - 1
    g_day_no = 365 * gy2 + (gy2 + 3) // 4 - (gy2 + 99) // 100 + (gy2 + 399) // 400
    g_day_no += g_d_m[gm2] + gd2
    if gm > 2 and ((gy % 4 == 0 and gy % 100 != 0) or gy % 400 == 0):
        g_day_no += 1
    j_day_no = g_day_no - 79
    j_np = j_day_no // 12053
    j_day_no %= 12053
    jy = 979 + 33 * j_np + 4 * (j_day_no // 1461)
    j_day_no %= 1461
    if j_day_no >= 366:
        jy += (j_day_no - 1) // 365
        j_day_no = (j_day_no - 1) % 365
    if j_day_no < 186:
        jm = 1 + j_day_no // 31
        jd = 1 + j_day_no % 31
    else:
        jm = 7 + (j_day_no - 186) // 30
        jd = 1 + (j_day_no - 186) % 30
    return jy, jm, jd


def _fmt(value: float) -> str:
    """Format a reading without needless zeros (23.0 -> 23)."""
    return ("%.1f" % value).rstrip("0").rstrip(".")


def _sensor_name(ip: str) -> str:
    """Return the configured sensor name for the IP, or the default name."""
    try:
        from core import store
        with store.printers_lock:
            for printer in store.PRINTERS:
                if str(printer.get("ip") or "") == ip and printer.get("name"):
                    return str(printer["name"])
    except Exception:
        pass
    return SENSOR_NAME


def _now_stamp() -> str:
    """Return the current Jalali date and time as 'YYYY/MM/DD - HH:MM'."""
    try:
        from zoneinfo import ZoneInfo
        now = datetime.now(ZoneInfo("Asia/Tehran"))
    except Exception:
        now = datetime.now()
    jy, jm, jd = _jalali(now.year, now.month, now.day)
    return "%04d/%02d/%02d - %02d:%02d" % (jy, jm, jd, now.hour, now.minute)


def build_status_text(ip: str = SENSOR_IP) -> str:
    """Return the current sensor status as SMS text, or raise ValueError on no data."""
    with db_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT port, kind, value, unit, timestamp FROM sensor_readings "
            "WHERE printer_ip = %s ORDER BY timestamp DESC LIMIT 20",
            (ip,),
        )
        rows = cur.fetchall()
    if not rows:
        raise ValueError("no sensor readings found")

    latest: dict = {}
    for port, kind, value, unit, _ts in rows:
        key = (int(port or 1), kind)
        if key not in latest:
            latest[key] = (float(value), unit or ("°C" if kind == "temperature" else "%"))
    ports = sorted({port for port, _ in latest})
    if not ports:
        raise ValueError("no sensor readings found")

    parts = ["وضعیت %s (%s)" % (_sensor_name(ip), _now_stamp())]
    for port in ports:
        pieces = []
        temp = latest.get((port, "temperature"))
        hum = latest.get((port, "humidity"))
        if temp:
            pieces.append("دما %s%s" % (_fmt(temp[0]), temp[1]))
        if hum:
            pieces.append("رطوبت %s%s" % (_fmt(hum[0]), hum[1]))
        if pieces:
            parts.append("پورت %d: %s" % (port, "، ".join(pieces)))
    return " / ".join(parts)
