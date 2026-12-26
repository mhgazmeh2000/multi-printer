# =============================================================================
# @file:         web/routes/users.py
# @brief:        Admin pages and API routes for managing users and their office access.
# @details:      Responsibilities: Render the users page and handle user CRUD.
#                Main API: users_page(), api_office_options(), api_users(), api_user_add(),
#                api_user_reset_password(), api_user_role(), api_user_verify(), api_user_access()
#                (+8 more)
#                Side effects: network I/O, sends e-mail, defines HTTP routes, file I/O
# @dependencies: internal: config, core.groups, core.security_audit, core.sensor_alert,
#                core.time_utils, models, utils, web.auth | external: flask, flask_login
# @notes:        None.
# =============================================================================

"""User management and system settings routes."""

import json
import logging
import os
import re
import secrets
from datetime import datetime, timedelta, timezone

from flask import Blueprint, jsonify, render_template, request, url_for
from flask_login import current_user

from config import settings
from core.groups import load_groups
from models import User
from web.auth import users_access_required
from utils import generate_reset_token, hash_token, send_email
from core.security_audit import log_security_event, SecurityEvent, Severity
from core.sms import broken_contacts, load_history, now_utc, record_history
from core.time_utils import to_utc_z

bp = Blueprint("users", __name__)
log = logging.getLogger("PrinterMonitor")

def _allowed_offices() -> set:
    """Return the set of office IDs that are allowed."""
    office_ids = set((getattr(settings, "OFFICE_SUBNETS", {}) or {}).keys())
    office_ids.update(group["id"] for group in load_groups() if group.get("id"))
    return office_ids


def _office_options() -> list:
    """Return the office choices for the user form."""
    name_map = {
        "imamat": "دفتر امامت",
        "soroush": "دفتر سروش",
        "falestin": "دفتر فلسطین",
        "elahiye": "دفتر الهیه",
        "other": "سایر",
    }
    options = [
        {"id": office_id, "name": name_map.get(office_id, office_id), "type": "office"}
        for office_id in (getattr(settings, "OFFICE_SUBNETS", {}) or {})
    ]
    options.extend(
        {"id": group["id"], "name": group["name"], "type": "custom"}
        for group in load_groups()
        if group.get("id") and group.get("name")
    )
    return options
ALLOWED_MODULES = {"printers", "logs", "excel", "users"}


def _audit_user_action(event_type, target, details, success=True):
    """Write an audit log entry for a user-management action."""
    log_security_event(
        event_type,
        severity=Severity.INFO if success else Severity.WARNING,
        user_identifier=getattr(current_user, "username", None),
        user_id=getattr(current_user, "id", None),
        ip_address=request.remote_addr,
        user_agent=request.headers.get("User-Agent"),
        endpoint=request.endpoint,
        success=success,
        details=json.dumps({
            "target_user_id": getattr(target, "id", None),
            "target_username": getattr(target, "username", None),
            **details,
        }, ensure_ascii=False),
    )

USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{3,32}$")


def _validate_username(username: str):
    """Validate a username and raise an error when it is invalid."""
    if not username:
        return "username الزامی است"
    if not USERNAME_RE.fullmatch(username):
        return "نام کاربری فقط باید با حروف انگلیسی، عدد، نقطه، خط تیره یا زیرخط باشد"
    return None


def _normalize_selection(values, allowed_values):
    """Return the selected values that are allowed, with duplicates removed."""
    normalized = []
    for value in values or []:
        text = str(value).strip().lower()
        if text in allowed_values and text not in normalized:
            normalized.append(text)
    return normalized


def _serialize_user(user: User) -> dict:
    """Convert a user record to a JSON-serializable dictionary."""
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "role": user.role,
        "is_verified": bool(user.is_verified),
        "is_active": bool(user.is_active),
        "allowed_offices": list(getattr(user, "allowed_offices", []) or []),
        "allowed_modules": list(getattr(user, "allowed_modules", []) or []),
        "last_login_at": user.last_login_at,
        "created_at": user.created_at,
        "updated_at": user.updated_at,
    }


@bp.route("/users")
@users_access_required
def users_page():
    """Render the user management page."""

    return render_template("users.html", load_dashboard_scripts=False, office_options=_office_options())


@bp.route("/api/users/office-options", methods=["GET"])
@users_access_required
def api_office_options():
    """Return the list of offices that can be assigned to users."""

    return jsonify({"offices": _office_options()})


@bp.route("/api/users", methods=["GET"])
@users_access_required
def api_users():
    """Return all users, with optional whitelist sorting."""

    sort_by = request.args.get("sort_by") or request.args.get("sort")
    sort_order = request.args.get("sort_order") or request.args.get("order")
    users = [u for u in User.all(sort_by=sort_by, sort_order=sort_order) if u]
    return jsonify({"users": [_serialize_user(u) for u in users], "total": len(users)})


@bp.route("/api/users", methods=["POST"])
@users_access_required
def api_user_add():
    """Create a user from the JSON body."""

    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip()
    email = (data.get("email") or "").strip().lower()
    role = (data.get("role") or "viewer").strip().lower()
    allowed_offices = data.get("allowed_offices") or []
    allowed_modules = data.get("allowed_modules") or []
    allowed_offices = _normalize_selection(allowed_offices, _allowed_offices())
    allowed_modules = _normalize_selection(allowed_modules, ALLOWED_MODULES)
    if role == "admin":
        allowed_offices = []
        allowed_modules = []

    username_error = _validate_username(username)
    if username_error:
        return jsonify({"error": username_error}), 400
    if not email:
        return jsonify({"error": "email الزامی است"}), 400
    if role not in ("admin", "manager", "viewer"):
        return jsonify({"error": "role نامعتبر است"}), 400
    if role == "admin" and getattr(current_user, "role", None) != "admin":
        return jsonify({"error": "فقط admin می‌تواند کاربر با نقش admin بسازد"}), 403
    if User.find_by_identifier(username):
        return jsonify({"error": "نام کاربری تکراری است"}), 400
    if User.find_by_email(email):
        return jsonify({"error": "ایمیل تکراری است"}), 400

    temp_password = secrets.token_urlsafe(12)
    user = User.create(
        username=username,
        email=email,
        password=temp_password,
        role=role,
        is_verified=True,
        allowed_offices=allowed_offices,
        allowed_modules=allowed_modules,
    )
    if not user:
        return jsonify({"error": "unable to create user"}), 500

    token = generate_reset_token(user.id, user.email)
    token_hash = hash_token(token)
    expires_at = to_utc_z(datetime.now(timezone.utc) + timedelta(hours=1))
    user.set_reset_token(token_hash, expires_at)
    reset_link = url_for("auth.reset_password", token=token, _external=True)
    text_body = (
        f"یک حساب کاربری برای شما ایجاد شده است.\n"
        f"نام کاربری: {username}\n"
        f"برای تنظیم رمز عبور روی لینک زیر کلیک کنید:\n{reset_link}\n\n"
        "این لینک فقط یک‌بار و تا ۱ ساعت معتبر است."
    )
    html_body = (
        f"<p>یک حساب کاربری برای شما ایجاد شده است.</p>"
        f"<p>نام کاربری: <strong>{username}</strong></p>"
        f"<p><a href='{reset_link}'>تنظیم رمز عبور</a></p>"
        f"<p>این لینک فقط یک‌بار و تا ۱ ساعت معتبر است.</p>"
    )
    email_sent = send_email("تنظیم رمز عبور اولیه", user.email, text_body, html_body)
    _audit_user_action(SecurityEvent.USER_CREATED, user, {
        "role": role,
        "allowed_offices": allowed_offices,
        "allowed_modules": allowed_modules,
        "email_sent": email_sent,
    })
    payload = _serialize_user(user)
    payload["email_sent"] = email_sent
    return jsonify({"status": "ok", "user": payload})


@bp.route("/api/users/<int:user_id>/reset-password", methods=["POST"])
@users_access_required
def api_user_reset_password(user_id):
    """Send a password reset email to a specific user."""
    target = User.get(user_id)
    if not target:
        return jsonify({"error": "user not found"}), 404

    # 🔒 P0-4: affect admin account (role/remove/reset password) only
    # allowed for admin; Otherwise, the manager could
    # demote or remove the admin.
    if target.role == "admin" and getattr(current_user, "role", None) != "admin":
        return jsonify({"error": "بازنشانی رمز admin فقط توسط admin مجاز است"}), 403

    token = generate_reset_token(target.id, target.email)
    token_hash = hash_token(token)
    expires_at = to_utc_z(datetime.now(timezone.utc) + timedelta(hours=1))
    target.set_reset_token(token_hash, expires_at)
    reset_link = url_for("auth.reset_password", token=token, _external=True)
    text_body = (
        f"برای بازنشانی رمز عبور روی لینک زیر کلیک کنید:\n{reset_link}\n\n"
        "این لینک فقط یک‌بار و تا ۱ ساعت معتبر است."
    )
    html_body = (
        f"<p>برای بازنشانی رمز عبور روی لینک زیر کلیک کنید:</p>"
        f"<p><a href='{reset_link}'>{reset_link}</a></p>"
        f"<p>این لینک فقط یک‌بار و تا ۱ ساعت معتبر است.</p>"
    )
    email_sent = send_email("بازنشانی رمز عبور", target.email, text_body, html_body)
    _audit_user_action(SecurityEvent.PASSWORD_RESET_REQUESTED, target, {
        "email_sent": email_sent,
    })
    return jsonify({"status": "ok", "email_sent": email_sent})


@bp.route("/api/users/<int:user_id>/role", methods=["POST"])
@users_access_required
def api_user_role(user_id):
    """Change the role of a user."""

    data = request.get_json() or {}
    role = (data.get("role") or "").strip().lower()
    if role not in ("admin", "manager", "viewer"):
        return jsonify({"error": "role نامعتبر است"}), 400
    if role == "admin" and getattr(current_user, "role", None) != "admin":
        return jsonify({"error": "فقط admin می‌تواند نقش admin بدهد"}), 403

    target = User.get(user_id)
    if not target:
        return jsonify({"error": "user not found"}), 404
    # 🔒 P0-4: affect admin account (role/remove/reset password) only
    # allowed for admin; Otherwise, the manager could
    # demote or remove the admin.
    if target.role == "admin" and getattr(current_user, "role", None) != "admin":
        return jsonify({"error": "تغییر نقش یک admin فقط توسط admin مجاز است"}), 403
    if int(target.id) == int(current_user.id):
        return jsonify({"error": "نمی‌توانید نقش کاربری خودتان را تغییر دهید"}), 403

    old_role = target.role
    if target.role == "admin" and role != "admin":
        admins = [u for u in User.all() if u and u.role == "admin"]
        if len(admins) <= 1:
            return jsonify({"error": "حداقل یک admin باید باقی بماند"}), 400

    if target.set_role(role):
        if role == "admin":
            target.set_verified(True)
            target.set_access(allowed_offices=[], allowed_modules=[])
        _audit_user_action(SecurityEvent.USER_ROLE_CHANGED, target, {"old_role": old_role, "new_role": role})
        return jsonify({"status": "ok", "user": _serialize_user(target)})
    return jsonify({"error": "unable to update role"}), 500


@bp.route("/api/users/<int:user_id>/verify", methods=["POST"])
@users_access_required
def api_user_verify(user_id):
    """Set the verified flag of a user."""

    data = request.get_json(silent=True) or {}
    target = User.get(user_id)
    if not target:
        return jsonify({"error": "user not found"}), 404
    # 🔒 A user must not change their own verification flag: un-verifying
    # themselves would lock them out of every verified-only page.
    if int(target.id) == int(current_user.id):
        return jsonify({"error": "نمی‌توانید وضعیت تأیید خودتان را تغییر دهید"}), 403

    verified = data.get("is_verified")
    if verified is None:
        verified = not target.is_verified
    verified = bool(verified)

    if target.role == "admin" and not verified:
        admins = [u for u in User.all() if u and u.role == "admin"]
        if len(admins) <= 1:
            return jsonify({"error": "حداقل یک admin باید تأیید شده بماند"}), 400

    if target.set_verified(verified):
        _audit_user_action(SecurityEvent.USER_VERIFICATION_CHANGED, target, {"is_verified": verified})
        return jsonify({"status": "ok", "user": _serialize_user(target)})
    return jsonify({"error": "unable to update verification"}), 500


@bp.route("/api/users/<int:user_id>/access", methods=["POST"])
@users_access_required
def api_user_access(user_id):
    """Change the allowed offices and modules of a user."""

    data = request.get_json(silent=True) or {}
    target = User.get(user_id)
    if not target:
        return jsonify({"error": "user not found"}), 404
    if int(target.id) == int(current_user.id):
        return jsonify({"error": "نمی‌توانید دسترسی کاربری خودتان را تغییر دهید"}), 403

    allowed_offices = data.get("allowed_offices") or []
    allowed_modules = data.get("allowed_modules") or []
    if target.role == "admin":
        target.set_access(allowed_offices=[], allowed_modules=[])
        _audit_user_action(SecurityEvent.USER_ACCESS_CHANGED, target, {"full_access": True})
        return jsonify({"status": "ok", "user": _serialize_user(target), "full_access": True})
    allowed_offices = _normalize_selection(allowed_offices, _allowed_offices())
    allowed_modules = _normalize_selection(allowed_modules, ALLOWED_MODULES)
    if target.set_access(allowed_offices=allowed_offices, allowed_modules=allowed_modules):
        _audit_user_action(SecurityEvent.USER_ACCESS_CHANGED, target, {
            "allowed_offices": allowed_offices,
            "allowed_modules": allowed_modules,
        })
        return jsonify({"status": "ok", "user": _serialize_user(target)})
    return jsonify({"error": "unable to update access"}), 500


@bp.route("/api/users/<int:user_id>", methods=["DELETE"])
@users_access_required
def api_delete_user(user_id):
    """Delete a user."""

    target = User.get(user_id)
    if not target:
        return jsonify({"error": "user not found"}), 404

    # 🔒 P0-4: affect admin account (role/remove/reset password) only
    # allowed for admin; Otherwise, the manager could
    # demote or remove the admin.
    if target.role == "admin" and getattr(current_user, "role", None) != "admin":
        return jsonify({"error": "حذف حساب admin فقط توسط admin مجاز است"}), 403

    if int(target.id) == int(current_user.id):
        return jsonify({"error": "cannot delete current user"}), 400

    if target.role == "admin":
        admins = [u for u in User.all() if u and u.role == "admin"]
        if len(admins) <= 1:
            return jsonify({"error": "حداقل یک admin باید باقی بماند"}), 400

    if target.delete():
        _audit_user_action(SecurityEvent.USER_DELETED, target, {"deleted_user_id": user_id})
        return jsonify({"status": "deleted", "user_id": user_id})
    return jsonify({"error": "unable to delete user"}), 500


@bp.route("/api/users/<int:user_id>/sensor-alert", methods=["GET"])
@users_access_required
def api_user_sensor_alert_get(user_id):
    """Get sensor alert email settings for a user."""
    target = User.get(user_id)
    if not target:
        return jsonify({"error": "user not found"}), 404
    from core.sensor_alert import load_config
    return jsonify(load_config())


@bp.route("/api/users/<int:user_id>/sensor-alert", methods=["POST"])
@users_access_required
def api_user_sensor_alert_set(user_id):
    """Save sensor alert email settings for a user."""
    target = User.get(user_id)
    if not target:
        return jsonify({"error": "user not found"}), 404

    data = request.get_json(silent=True) or {}
    enabled = bool(data.get("sensor_alert_enabled", False))
    temp_warning = float(data.get("sensor_temp_warning", 30))
    temp_critical = float(data.get("sensor_temp_critical", 35))
    hum_warning_high = float(data.get("sensor_hum_warning_high", 70))
    hum_critical_high = float(data.get("sensor_hum_critical_high", 80))
    hum_warning_low = float(data.get("sensor_hum_warning_low", 20))
    cooldown_minutes = int(data.get("sensor_alert_cooldown_minutes", 30))
    start_hour = int(data.get("sensor_alert_start_hour", 0))
    end_hour = int(data.get("sensor_alert_end_hour", 24))

    # Validate ranges
    if not (0 <= start_hour <= 24 and 0 <= end_hour <= 24):
        return jsonify({"error": "ساعت شروع/پایان باید بین 0 تا 24 باشد"}), 400
    if cooldown_minutes < 0:
        return jsonify({"error": "فاصله ارسال نمی‌تواند منفی باشد"}), 400

    if target.set_sensor_alert(
        enabled=enabled,
        temp_warning=temp_warning,
        temp_critical=temp_critical,
        hum_warning_high=hum_warning_high,
        hum_critical_high=hum_critical_high,
        hum_warning_low=hum_warning_low,
        cooldown_minutes=cooldown_minutes,
        start_hour=start_hour,
        end_hour=end_hour,
    ):
        _audit_user_action(SecurityEvent.USER_ACCESS_CHANGED, target, {
            "sensor_alert_enabled": enabled,
        })
        return jsonify({"status": "ok", "user": _serialize_user(target)})
    return jsonify({"error": "unable to update sensor alert settings"}), 500

@bp.route("/api/sensor-alert", methods=["GET"])
@users_access_required
def api_sensor_alert_get():
    """Return sensor-alert settings, templates, defaults and placeholder guide."""

    from core.sensor_alert import load_config, get_placeholders_info, get_default_templates
    config = load_config()
    return jsonify({
        **config,
        "placeholders": get_placeholders_info(),
        "defaults": get_default_templates(),
    })


@bp.route("/api/sensor-alert", methods=["POST"])
@users_access_required
def api_sensor_alert_set():
    """Save sensor-alert settings and message templates (independent channels)."""

    from core.sensor_alert import (
        save_config, load_config, validate_template_values,
    )
    data = request.get_json(silent=True) or {}
    config = load_config()
    template_values, errors, invalid = validate_template_values(data, current=config)
    if errors:
        return jsonify({
            "error": "; ".join(errors.values()),
            "errors": errors,
            "invalid_placeholders": invalid,
        }), 400
    config.update(template_values)
    config["enabled"] = bool(data.get("enabled", config.get("enabled", False)))
    config["recipient_emails"] = data.get("recipient_emails", config.get("recipient_emails", []))
    config["user_ids"] = [int(x) for x in (data.get("user_ids", config.get("user_ids", [])))]
    config["email_enabled"] = bool(data.get("email_enabled", config.get("email_enabled", True)))
    config["sms_enabled"] = bool(data.get("sms_enabled", config.get("sms_enabled", True)))
    config["temp_warning"] = float(data.get("temp_warning", config.get("temp_warning", 30)))
    config["temp_critical"] = float(data.get("temp_critical", config.get("temp_critical", 35)))
    config["hum_warning_high"] = float(data.get("hum_warning_high", config.get("hum_warning_high", 70)))
    config["hum_critical_high"] = float(data.get("hum_critical_high", config.get("hum_critical_high", 80)))
    config["hum_warning_low"] = float(data.get("hum_warning_low", config.get("hum_warning_low", 20)))
    config["cooldown_minutes"] = int(data.get("cooldown_minutes", config.get("cooldown_minutes", 30)))
    config["start_hour"] = int(data.get("start_hour", config.get("start_hour", 0)))
    config["end_hour"] = int(data.get("end_hour", config.get("end_hour", 24)))
    save_config(config)
    return jsonify({"status": "ok", "config": config})


@bp.route("/api/sensor-alert/preview", methods=["POST"])
@users_access_required
def api_sensor_alert_preview():
    """Render sample SMS/e-mail previews using the same backend template engine."""

    from core.sensor_alert import (
        load_config, validate_template_values, render_alert_preview,
    )
    data = request.get_json(silent=True) or {}
    current = load_config()
    values, errors, invalid = validate_template_values(data, current=current)
    if errors:
        return jsonify({
            "error": "; ".join(errors.values()),
            "errors": errors,
            "invalid_placeholders": invalid,
        }), 400
    return jsonify({"preview": render_alert_preview(values)})

# ─── System Settings (Google, SMTP) ──────────────────────────
_SYSTEM_CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'system_config.json')

# Fields that can be edited from the admin panel
_SYSTEM_FIELDS = [
    'GOOGLE_CLIENT_ID', 'GOOGLE_CLIENT_SECRET',
    'MAIL_SERVER', 'MAIL_PORT', 'MAIL_USE_TLS',
    'MAIL_USERNAME', 'MAIL_PASSWORD',
    'CAPTCHA_PROVIDER', 'RECAPTCHA_SITE_KEY', 'RECAPTCHA_SECRET_KEY',
    'MELIPAYAMAK_USERNAME', 'MELIPAYAMAK_PASSWORD', 'MELIPAYAMAK_FROM',
]

# Secret fields: returned masked, and kept unchanged when the masked value is sent back.
_SECRET_FIELDS = ('GOOGLE_CLIENT_SECRET', 'MAIL_PASSWORD', 'RECAPTCHA_SECRET_KEY', 'MELIPAYAMAK_PASSWORD')

def _load_system_config():
    """Load the system configuration from its JSON file."""
    import json
    try:
        if os.path.exists(_SYSTEM_CONFIG_FILE):
            with open(_SYSTEM_CONFIG_FILE, 'r', encoding='utf-8') as f:
                return json.load(f) or {}
    except Exception:
        pass
    return {}

def _save_system_config(cfg):
    """Save the system configuration to its JSON file."""
    import json
    with open(_SYSTEM_CONFIG_FILE, 'w', encoding='utf-8') as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)


@bp.route("/api/system-settings", methods=["GET"])
@users_access_required
def api_system_settings_get():
    """Return the system settings."""

    cfg = _load_system_config()
    # Return only the fields we allow editing (mask secrets partially)
    result = {}
    for key in _SYSTEM_FIELDS:
        val = cfg.get(key, '')
        if key == 'CAPTCHA_PROVIDER' and not val:
            val = 'altcha'  # the default provider when nothing has been chosen yet
        if key in _SECRET_FIELDS and val:
            # Mask secret: show first 4 + last 4 chars
            if len(val) > 8:
                result[key] = val[:4] + '•' * (len(val) - 8) + val[-4:]
            else:
                result[key] = '•' * len(val)
        else:
            result[key] = val
    from config import settings as live
    return jsonify({
        "status": "ok",
        "settings": result,
        "fields": _SYSTEM_FIELDS,
        # True when the server's CAPTCHA_ENABLED=false switch turns off every provider.
        "captcha_env_disabled": not live.CAPTCHA_ENABLED,
        # True when the server's ALTCHA_ENABLED=false switch turns off the ALTCHA provider.
        "altcha_env_disabled": not live.ALTCHA_ENABLED,
        # True when ALTCHA_HMAC_SECRET is empty: ALTCHA is then off (Fail-Open) until it is set.
        "altcha_secret_missing": not live.ALTCHA_HMAC_SECRET,
    })


@bp.route("/api/system-settings", methods=["POST"])
@users_access_required
def api_system_settings_set():
    """Save the system settings."""

    data = request.get_json(silent=True) or {}
    cfg = _load_system_config()

    provider = data.get('CAPTCHA_PROVIDER')
    if provider is not None and str(provider).strip().lower() not in ('altcha', 'recaptcha', 'none'):
        return jsonify({"error": "CAPTCHA_PROVIDER must be altcha, recaptcha or none"}), 400

    # Update only provided fields (secrets that are masked get special handling)
    for key in _SYSTEM_FIELDS:
        if key in data:
            val = data[key]
            # If value contains masking chars, it means user didn't change it
            if key in _SECRET_FIELDS:
                if val and '•' in val:
                    continue  # Keep old value
            if key == 'CAPTCHA_PROVIDER':
                val = str(val).strip().lower()
            if key == 'MAIL_PORT':
                try:
                    val = int(val)
                except (ValueError, TypeError):
                    val = 587
            if key == 'MAIL_USE_TLS':
                val = bool(val) if not isinstance(val, bool) else val
            cfg[key] = val

    _save_system_config(cfg)

    # Audit
    try:
        _audit_user_action(
            current_user.id,
            "system_settings_changed",
            {"changed_keys": [k for k in data.keys() if k in _SYSTEM_FIELDS]}
        )
    except Exception:
        pass

    # Reload settings in the running app
    try:
        from config import settings
        for key in _SYSTEM_FIELDS:
            if hasattr(settings, key) and key in cfg:
                setattr(settings, key, cfg[key])
    except Exception:
        pass

    return jsonify({"status": "ok", "message": "تنظیمات با موفقیت ذخیره شد. نیاز به ریستارت سرور برای اعمال کامل تغییرات است."})


@bp.route("/api/system-settings/test-email", methods=["POST"])
@users_access_required
def api_system_settings_test_email():
    """Send a test email to verify SMTP settings."""
    from config import settings
    import smtplib
    from email.mime.text import MIMEText

    data = request.get_json(silent=True) or {}
    to_email = data.get("to_email", settings.MAIL_USERNAME)

    if not settings.MAIL_SERVER or not settings.MAIL_USERNAME:
        return jsonify({"error": "SMTP server or username not configured"}), 400

    try:
        msg = MIMEText("این یک ایمیل تست از سیستم مانیتورینگ پرینتر است.", "plain", "utf-8")
        msg["Subject"] = "تست ایمیل - مانیتورینگ پرینتر"
        msg["From"] = settings.MAIL_USERNAME
        msg["To"] = to_email

        with smtplib.SMTP(settings.MAIL_SERVER, settings.MAIL_PORT) as server:
            server.starttls()
            server.login(settings.MAIL_USERNAME, settings.MAIL_PASSWORD)
            server.send_message(msg)

        return jsonify({"status": "ok", "message": f"ایمیل تست به {to_email} ارسال شد."})
    except Exception as e:
        return jsonify({"error": f"خطا در ارسال ایمیل: {str(e)}"}), 500


# ─── SMS (Melipayamak) ───────────────────────────────────────

@bp.route("/api/sms/history", methods=["GET"])
@users_access_required
def api_sms_history():
    """Return the saved SMS history, newest first, with optional filters."""
    from core.sms import filter_history

    limit = request.args.get("limit") or request.args.get("count") or request.args.get("n") or request.args.get("max")
    to = (request.args.get("to") or request.args.get("phone") or request.args.get("recipient")
         or request.args.get("number") or request.args.get("q_to"))
    ok = None
    if "ok" in request.args:
        ok = request.args.get("ok")
    elif "success" in request.args:
        ok = request.args.get("success")
    elif "sent" in request.args:
        ok = request.args.get("sent")
    status = request.args.get("status")
    text = request.args.get("q") or request.args.get("text") or request.args.get("search")
    offset = request.args.get("offset") or request.args.get("skip")
    order = request.args.get("order")
    channel = request.args.get("channel") or request.args.get("type")
    sort_by = request.args.get("sort_by") or request.args.get("sort")
    sort_order = request.args.get("sort_order") or order
    items = filter_history(to=to, ok=ok, status=status, text=text, limit=limit, offset=offset, order=order, channel=channel, sort_by=sort_by, sort_order=sort_order)
    return jsonify({"items": items, "total": len(items)})


@bp.route("/api/sms/history", methods=["DELETE"])
@bp.route("/api/sms/history/<int:index>", methods=["DELETE"])
@bp.route("/api/sms/history/delete", methods=["POST"])
@users_access_required
def api_sms_history_delete(index=None):
    """Delete SMS history entries (one, many, or all)."""
    from core.sms import delete_history_entries

    data = request.get_json(silent=True) or {}
    all_flag = data.get("all") if "all" in data else request.args.get("all")
    to = (data.get("to") or data.get("phone") or data.get("recipient") or data.get("number")
         or request.args.get("to") or request.args.get("phone"))
    at = data.get("at") or data.get("timestamp") or request.args.get("at")
    rec_id = data.get("rec_id") or request.args.get("rec_id")
    indices = data.get("indices")
    idx = data.get("index")
    if idx is None:
        idx = request.args.get("index")
    if index is not None:
        deleted = delete_history_entries(index=index)
    elif indices is not None:
        deleted = delete_history_entries(indices=indices)
    elif idx is not None:
        deleted = delete_history_entries(index=idx)
    elif all_flag in (True, "true", "1", "all", "yes"):
        deleted = delete_history_entries(all=True)
    elif to or at or rec_id:
        deleted = delete_history_entries(to=to, at=at, rec_id=rec_id)
    elif data.get("ids") is not None:
        deleted = delete_history_entries(indices=data.get("ids"))
    else:
        # default: clear all
        deleted = delete_history_entries(all=True)
    return jsonify({"status": "deleted", "deleted": deleted})


@bp.route("/api/sms/history/refresh-delivery", methods=["POST"])
@users_access_required
def api_sms_history_refresh_delivery():
    """Refresh delivery status for SMS history entries (GetDeliveries2)."""
    from core.sms import refresh_delivery_status

    data = request.get_json(silent=True) or {}
    all_flag = data.get("all") in (True, "true", "1", "all", "yes")
    pending_only = data.get("pending_only", True)
    if pending_only in (False, "false", "0", "no"):
        pending_only = False
    to = data.get("to") or data.get("phone") or data.get("recipient")
    at = data.get("at") or data.get("timestamp")
    rec_id = data.get("rec_id")
    updated = refresh_delivery_status(to=to, at=at, rec_id=rec_id,
                                     all=all_flag, pending_only=pending_only)
    return jsonify({"status": "ok", "updated": len(updated),
                    "items": updated})


def _load_sms_contacts(cfg=None):
    """Return the saved SMS contacts as a list of {name, phone}."""
    if cfg is None:
        cfg = _load_system_config()
    contacts = cfg.get("SMS_CONTACTS")
    if not isinstance(contacts, list):
        return []
    return [
        {"name": str(c.get("name") or "").strip(), "phone": str(c.get("phone") or "").strip()}
        for c in contacts
        if isinstance(c, dict) and str(c.get("phone") or "").strip()
    ]


@bp.route("/api/sms/contacts", methods=["GET"])
@users_access_required
def api_sms_contacts_get():
    """Return the saved SMS contacts."""
    return jsonify({"contacts": _load_sms_contacts()})


@bp.route("/api/sms/sensor-text", methods=["GET"])
@users_access_required
def api_sms_sensor_text():
    """Return the current sensor status as SMS text, for the test tick."""
    from core.sensor_status import build_status_text

    try:
        text = build_status_text()
    except ValueError:
        return jsonify({"error": "خوانشی از سنسور در دیتابیس نیست"}), 404
    except Exception as exc:
        log.exception("Failed to build sensor status text: %s", exc)
        return jsonify({"error": "خطا در خواندن وضعیت سنسور"}), 500
    return jsonify({"status": "ok", "text": text})


@bp.route("/api/sms/contacts/health", methods=["GET"])
@users_access_required
def api_sms_contacts_health():
    """Return the phones whose last sends failed, with the last error."""
    return jsonify({"broken": broken_contacts()})


@bp.route("/api/sms/contacts", methods=["POST"])
@users_access_required
def api_sms_contacts_set():
    """Replace the saved SMS contacts with the posted list."""
    from core.sms import normalize_phone

    data = request.get_json(silent=True) or {}
    contacts = data.get("contacts")
    if not isinstance(contacts, list):
        return jsonify({"error": "contacts باید آرایه باشد"}), 400
    cleaned = []
    seen = set()
    for item in contacts:
        if not isinstance(item, dict):
            continue
        phone = normalize_phone(item.get("phone"))
        if not phone:
            return jsonify({"error": "شماره موبایل نامعتبر در مخاطبین"}), 400
        if phone in seen:
            continue
        seen.add(phone)
        cleaned.append({"name": str(item.get("name") or "").strip()[:80], "phone": phone})
    cfg = _load_system_config()
    cfg["SMS_CONTACTS"] = cleaned
    _save_system_config(cfg)
    return jsonify({"status": "ok", "contacts": cleaned})


def _load_email_contacts(cfg=None):
    """Return the saved e-mail contacts as a list of {name, email}."""
    if cfg is None:
        cfg = _load_system_config()
    contacts = cfg.get("EMAIL_CONTACTS")
    if not isinstance(contacts, list):
        return []
    return [
        {"name": str(c.get("name") or "").strip(), "email": str(c.get("email") or "").strip()}
        for c in contacts
        if isinstance(c, dict) and str(c.get("email") or "").strip()
    ]


@bp.route("/api/email/contacts", methods=["GET"])
@bp.route("/api/sensor-alert/emails", methods=["GET"])
@users_access_required
def api_email_contacts_get():
    """Return the saved e-mail contacts."""
    return jsonify({"contacts": _load_email_contacts()})


@bp.route("/api/email/contacts", methods=["POST"])
@bp.route("/api/sensor-alert/emails", methods=["POST"])
@users_access_required
def api_email_contacts_set():
    """Replace the saved e-mail contacts with the posted list."""
    import re
    data = request.get_json(silent=True) or {}
    contacts = data.get("contacts")
    if not isinstance(contacts, list):
        return jsonify({"error": "contacts باید آرایه باشد"}), 400
    cleaned = []
    seen = set()
    for item in contacts:
        if not isinstance(item, dict):
            continue
        email = str(item.get("email") or "").strip().lower()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
            return jsonify({"error": "ایمیل نامعتبر در مخاطبین"}), 400
        if email in seen:
            continue
        seen.add(email)
        cleaned.append({"name": str(item.get("name") or "").strip()[:80], "email": email})
    cfg = _load_system_config()
    cfg["EMAIL_CONTACTS"] = cleaned
    _save_system_config(cfg)
    return jsonify({"status": "ok", "contacts": cleaned})


@bp.route("/api/email/sensor-text", methods=["GET"])
@users_access_required
def api_email_sensor_text():
    """Return the current sensor status as e-mail text, for the test tick."""
    from core.sensor_status import build_status_text

    try:
        text = build_status_text()
    except ValueError:
        return jsonify({"error": "خوانشی از سنسور در دیتابیس نیست"}), 404
    except Exception as exc:
        log.exception("Failed to build sensor status text: %s", exc)
        return jsonify({"error": "خطا در خواندن وضعیت سنسور"}), 500
    return jsonify({"status": "ok", "text": text})


@bp.route("/api/email/send", methods=["POST"])
@users_access_required
def api_email_send():
    """Send an e-mail to every posted address and report one result per address."""
    import time
    from core import email as email_mod

    data = request.get_json(silent=True) or {}
    # Accept several field aliases (text/body/message, emails/recipients/to/numbers).
    text = str(data.get("text") or data.get("body") or data.get("message") or "").strip()
    subject = str(data.get("subject") or data.get("title") or "پیام سیستم مانیتورینگ پرینتر").strip()
    raw_emails = (data.get("emails") or data.get("recipients") or data.get("to")
                  or data.get("numbers") or data.get("addresses") or [])
    if not text:
        return jsonify({"error": "متن ایمیل الزامی است"}), 400
    if len(text) > 5000:
        return jsonify({"error": "متن ایمیل حداکثر ۵۰۰۰ کاراکتر است"}), 400
    if not settings.MAIL_SERVER or not settings.MAIL_USERNAME:
        return jsonify({"error": "ابتدا تنظیمات SMTP را در تنظیمات سیستم کامل کنید"}), 400
    if not isinstance(raw_emails, list):
        return jsonify({"error": "emails باید آرایه باشد"}), 400

    emails = []
    rejected = []
    for item in raw_emails:
        raw = str(item).strip() if not isinstance(item, dict) else str(item.get("email") or item.get("to") or "").strip()
        email = email_mod.normalize_email(raw)
        if not email:
            rejected.append(str(item))
        elif email not in emails:
            emails.append(email)
    if not emails:
        return jsonify({"error": "هیچ آدرس ایمیل معتبری انتخاب نشده است"}), 400
    if len(emails) > email_mod.MAX_RECIPIENTS:
        return jsonify({"error": f"حداکثر {MAX_RECIPIENTS} گیرنده در هر ارسال مجاز است"}), 400

    results = []
    history = []
    sent = 0
    for index, email in enumerate(emails):
        if index:
            time.sleep(0.5)
        ok = bool(email_mod.send_email(subject, email, text))
        if ok:
            sent += 1
        results.append({
            "email": email,
            "ok": ok,
            "message": "ارسال شد" if ok else "ارسال نشد",
        })
        history.append({
            "to": email, "text": text, "at": now_utc(), "ok": ok,
            "status": "ارسال شد" if ok else "ارسال نشد", "channel": "email",
            "delivery_status": "—",
        })
    from core.sms import record_history
    record_history(history)

    return jsonify({
        "status": "ok" if sent else "error",
        "sent": sent,
        "failed": len(emails) - sent,
        "results": results,
        "rejected": rejected,
    })


@bp.route("/api/sms/send", methods=["POST"])
@users_access_required
def api_sms_send():
    """Send an SMS to every posted number and report one result per number."""
    import time
    from core.sms import MAX_RECIPIENTS, SEND_DELAY_SECONDS, is_configured, normalize_phone, send_sms

    data = request.get_json(silent=True) or {}
    text = str(data.get("text") or "").strip()
    raw_numbers = data.get("numbers") or []
    is_flash = bool(data.get("is_flash") or data.get("flash") or data.get("isFlash"))
    if not text:
        return jsonify({"error": "متن پیامک الزامی است"}), 400
    if len(text) > 500:
        return jsonify({"error": "متن پیامک حداکثر ۵۰۰ کاراکتر است"}), 400
    if not is_configured():
        return jsonify({"error": "ابتدا تنظیمات ملی پیامک را در تنظیمات سیستم کامل کنید"}), 400
    if not isinstance(raw_numbers, list):
        return jsonify({"error": "numbers باید آرایه باشد"}), 400

    numbers = []
    rejected = []
    for item in raw_numbers:
        phone = normalize_phone(item)
        if not phone:
            rejected.append(str(item))
        elif phone not in numbers:
            numbers.append(phone)
    if not numbers:
        return jsonify({"error": "هیچ شماره موبایل معتبری انتخاب نشده است"}), 400
    if len(numbers) > MAX_RECIPIENTS:
        return jsonify({"error": f"حداکثر {MAX_RECIPIENTS} گیرنده در هر ارسال مجاز است"}), 400

    results = []
    history = []
    sent = 0
    for index, phone in enumerate(numbers):
        if index:
            time.sleep(SEND_DELAY_SECONDS)
        result = send_sms(phone, text, is_flash=is_flash)
        ok = bool(result.get("ok"))
        if ok:
            sent += 1
        results.append({
            "phone": phone,
            "ok": ok,
            "message": result.get("message"),
            "rec_id": result.get("rec_id"),
        })
        history.append({
            "to": phone, "text": text, "at": now_utc(), "ok": ok,
            "status": result.get("message") or "", "rec_id": result.get("rec_id"),
            "delivery_code": None, "delivery_status": ("در انتظار" if ok else (result.get("message") or "ناموفق")),
        })
    record_history(history)

    return jsonify({
        "status": "ok" if sent else "error",
        "sent": sent,
        "failed": len(numbers) - sent,
        "results": results,
        "rejected": rejected,
    })


@bp.route("/api/system-settings/sms-senders", methods=["POST"])
@users_access_required
def api_system_settings_sms_senders():
    """Return the sender numbers of the Melipayamak panel."""
    from core.sms import get_sender_numbers

    data = request.get_json(silent=True) or {}
    username = str(data.get("username") or "").strip()
    api_key = str(data.get("api_key") or "").strip()
    if "•" in api_key:
        api_key = ""  # masked value sent back: use the saved key
    result = get_sender_numbers(username, api_key)
    if not result.get("ok"):
        return jsonify({"error": result.get("message") or "خطا در دریافت شماره‌ها"}), 502
    return jsonify({"status": "ok", "numbers": result.get("numbers", [])})


@bp.route("/api/system-settings/test-sms", methods=["POST"])
@users_access_required
def api_system_settings_test_sms():
    """Send a test SMS to verify the Melipayamak settings."""
    from core.sms import normalize_phone, send_sms

    data = request.get_json(silent=True) or {}
    to_phone = str(data.get("to") or "").strip()
    if not normalize_phone(to_phone):
        return jsonify({"error": "شماره موبایل تست را وارد کنید"}), 400
    text = str(data.get("text") or "این یک پیامک تست از سیستم مانیتورینگ پرینتر است.").strip()
    username = str(data.get("username") or "").strip()
    api_key = str(data.get("api_key") or "").strip()
    sender = str(data.get("from") or "").strip()
    if "•" in api_key:
        api_key = ""  # masked value sent back: use the saved key
    # The settings form sends its unsaved values, so a test works before saving.
    result = send_sms(to_phone, text, username, api_key, sender)
    ok = bool(result.get("ok"))
    record_history([{
        "to": result.get("phone") or normalize_phone(to_phone), "text": text, "at": now_utc(), "ok": ok,
        "status": result.get("message") or "", "rec_id": result.get("rec_id"),
    }])
    if ok:
        return jsonify({"status": "ok", "message": f"پیامک تست به {result.get('phone', to_phone)} ارسال شد."})
    return jsonify({"error": f"خطا در ارسال پیامک: {result.get('message')}"}), 502
