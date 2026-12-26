"""Digest (system status since last visit) blueprint."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from flask import Blueprint, jsonify, render_template, request, url_for
from flask_login import current_user, login_required

from core import store
from core.alerting.alert_service import get_active_alerts
from core.database import get_all_logs
from core.time_utils import as_utc_datetime, to_filter_bound, utc_now_iso
from models import User

log = logging.getLogger("PrinterMonitor")
bp = Blueprint("digest", __name__)


def _parse_range():
    start = request.args.get("start")
    end = request.args.get("end")
    start = to_filter_bound(start) if start else None
    end = to_filter_bound(end) if end else None
    if not start and not end:
        last = getattr(current_user, "last_digest_at", None) or getattr(current_user, "last_seen_at", None)
        if last:
            start = to_filter_bound(last)
        end = utc_now_iso()
    if not end:
        end = utc_now_iso()
    return start, end


def _hours_between(start, end):
    try:
        s = as_utc_datetime(start) if start else None
        e = as_utc_datetime(end) if end else datetime.now(timezone.utc)
        if s:
            return max(1, int((e - s).total_seconds() / 3600) + 1)
    except Exception:
        pass
    return 72


def _printer_summary():
    with store.data_lock:
        data = dict(store.printer_data)
    total = len(store.PRINTERS)
    online = sum(1 for d in data.values() if d.get("online"))
    return total, online, max(0, total - online)


def _event_item(row, status="Active"):
    return {
        "id": row.get("id") or row.get("printer_ip"),
        "title": row.get("message") or row.get("title") or "رویداد",
        "type": row.get("severity") or row.get("type") or "info",
        "timestamp": row.get("timestamp"),
        "status": status,
        "link": None,
    }


@bp.route("/digest")
@bp.route("/dashboard/digest")
@login_required
def digest_page():
    return render_template("digest.html", load_dashboard_scripts=False, username=current_user.username)


@bp.route("/api/digest")
@login_required
def api_digest():
    start, end = _parse_range()
    hours = _hours_between(start, end)
    alerts = get_active_alerts(limit=20, since_hours=hours)
    important = []
    for a in alerts:
        ts = a.get("timestamp")
        if start and ts:
            try:
                if as_utc_datetime(ts) < as_utc_datetime(start):
                    continue
            except Exception:
                pass
        if end and ts:
            try:
                if as_utc_datetime(ts) > as_utc_datetime(end):
                    continue
            except Exception:
                pass
        important.append({
            "id": a.get("id"),
            "title": a.get("title"),
            "type": a.get("severity"),
            "timestamp": ts,
            "status": "Active",
            "link": None,
        })

    logs = get_all_logs(start=start, end=end, limit=100)
    resolved = []
    for row in logs:
        msg = (row.get("message") or "").lower()
        sev = (row.get("severity") or "").lower()
        if "آنلاین" in msg or "resolved" in msg or sev in ("info", "success"):
            resolved.append({
                "id": row.get("id") or row.get("printer_ip"),
                "title": row.get("message") or "رویداد",
                "type": sev or "info",
                "timestamp": row.get("timestamp"),
                "status": "Resolved",
                "link": None,
            })
            if len(resolved) >= 10:
                break

    total, online, offline = _printer_summary()
    active_alerts = get_active_alerts(limit=500, since_hours=hours)
    summary = {
        "printers_online": online,
        "printers_offline": offline,
        "active_alerts": len(active_alerts),
        "events_count": len(logs),
    }
    return jsonify({
        "summary": summary,
        "important_events": important[:10],
        "resolved_events": resolved[:10],
    })


@bp.route("/api/digest/acknowledge", methods=["POST"])
@login_required
def api_digest_acknowledge():
    try:
        current_user.acknowledge_digest()
    except Exception:
        pass
    return ("", 204)


@bp.route("/api/notifications")
@login_required
def api_notifications():
    last = getattr(current_user, "last_digest_at", None)
    alerts = get_active_alerts(limit=50, since_hours=72)
    items = []
    for a in alerts:
        ts = a.get("timestamp")
        read = True
        if last and ts:
            try:
                read = as_utc_datetime(ts) <= as_utc_datetime(last)
            except Exception:
                read = True
        items.append({
            "id": a.get("id"),
            "title": a.get("title"),
            "type": a.get("severity"),
            "timestamp": ts,
            "read": read,
            "link": None,
        })
    unread = sum(1 for i in items if not i["read"])
    return jsonify({"unread_count": unread, "notifications": items})


@bp.route("/api/notifications/<path:notif_id>/read", methods=["PUT", "POST"])
@login_required
def api_notification_read(notif_id):
    return ("", 204)


@bp.route("/api/notifications/mark_all_read", methods=["PUT", "POST"])
@login_required
def api_notifications_mark_all_read():
    try:
        current_user.acknowledge_digest()
    except Exception:
        pass
    return ("", 204)
