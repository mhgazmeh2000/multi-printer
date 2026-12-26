# =============================================================================
# @file:         web/auth.py
# @brief:        Authentication blueprint for login, registration, password reset and Google OAuth.
# @details:      Responsibilities: Handle sessions, safe redirects, user loading and auth routes.
#                Main API: init_auth(), load_user(), same_site_next_target(),
#                login_redirect_url(), has_role(), office_for_ip(), user_allowed_offices(),
#                user_allowed_modules() (+13 more)
#                Side effects: network I/O, defines HTTP routes
# @dependencies: internal: config, core, core.security_audit, core.time_utils, models, utils,
#                web.security | external: authlib, flask, flask_login, requests
# @notes:        Redirect targets are validated to stay on the same site (open-redirect guard).
#                Reads environment variables: ADMIN_SETUP_TOKEN.
# =============================================================================

"""Authentication blueprint for login, registration, reset, and Google OAuth."""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from functools import wraps

from authlib.integrations.flask_client import OAuth
from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required, login_user, logout_user
from flask_login import LoginManager

from config import settings
from models import User
from utils import generate_reset_token, hash_token, send_email, verify_reset_token
from web.captcha import PROVIDER_ALTCHA, active_provider, captcha_enabled, create_challenge, verify_captcha
from web.security import limiter
log = logging.getLogger("PrinterMonitor")

from core.security_audit import (
    log_security_event, SecurityEvent, Severity,
    count_recent_failed_logins,
    MAX_FAILED_ATTEMPTS_PER_USER, MAX_FAILED_ATTEMPTS_PER_IP,
    FAILED_ATTEMPT_WINDOW_MINUTES,
)
from core.time_utils import as_utc_datetime, to_utc_z


def _audit_context():
    """Reading context information for audit log."""
    return {
        "ip_address": request.remote_addr,
        "user_agent": (request.headers.get("User-Agent") or "")[:200],
        "endpoint": request.endpoint,
    }

auth_bp = Blueprint("auth", __name__)
login_manager = LoginManager()
oauth = OAuth()


def _api_unauthorized():
    """Return a JSON 401 response for API calls that are not authenticated."""
    login_url = login_redirect_url()
    if request.path.startswith("/api/") or request.is_json or "application/json" in request.headers.get("Accept", ""):
        return jsonify({"error": "unauthorized", "login_url": login_url}), 401
    return redirect(login_url)


def init_auth(app):
    """Configure Flask-Login and the authentication settings for the app."""

    app.config.setdefault("SECRET_KEY", settings.SECRET_KEY)
    app.config.setdefault("MAIL_SERVER", settings.MAIL_SERVER)
    app.config.setdefault("MAIL_PORT", settings.MAIL_PORT)
    app.config.setdefault("MAIL_USE_TLS", settings.MAIL_USE_TLS)
    app.config.setdefault("MAIL_USERNAME", settings.MAIL_USERNAME)
    app.config.setdefault("MAIL_PASSWORD", settings.MAIL_PASSWORD)
    app.config.setdefault("MAIL_USE_OAUTH", settings.MAIL_USE_OAUTH)
    app.config.setdefault("MAIL_OAUTH_CLIENT_ID", settings.MAIL_OAUTH_CLIENT_ID)
    app.config.setdefault("MAIL_OAUTH_CLIENT_SECRET", settings.MAIL_OAUTH_CLIENT_SECRET)
    app.config.setdefault("MAIL_OAUTH_REFRESH_TOKEN", settings.MAIL_OAUTH_REFRESH_TOKEN)
    app.config.setdefault("GOOGLE_CLIENT_ID", settings.GOOGLE_CLIENT_ID)
    app.config.setdefault("GOOGLE_CLIENT_SECRET", settings.GOOGLE_CLIENT_SECRET)

    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = "برای ادامه وارد شوید"
    login_manager.login_message_category = "warning"

    @login_manager.unauthorized_handler
    def unauthorized():
        """Login manager callback: return the unauthorized response."""
        return _api_unauthorized()

    oauth.init_app(app)
    if app.config.get("GOOGLE_CLIENT_ID") and app.config.get("GOOGLE_CLIENT_SECRET"):
        oauth.register(
            name="google",
            client_id=app.config["GOOGLE_CLIENT_ID"],
            client_secret=app.config["GOOGLE_CLIENT_SECRET"],
            server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
            client_kwargs={"scope": "openid email profile"},
        )


@login_manager.user_loader
def load_user(user_id):
    """Flask-Login user loader: return the user for a session id."""

    return User.get(user_id)


def _is_safe_next_url(target: str) -> bool:
    r"""
    Checking the security of the destination URL to prevent Open Redirect attack.
    Only internal relative paths are allowed (eg /dashboard, /printers).
    The following routes are skipped:
      - Absolute URL (http://..., https://...)
      - protocol-relative URLs (//evil.com)
      - URLs with scheme (javascript:, data:)
      - Any value containing `\` — including `/\evil.com`
      - Empty values or None

    **Why `\` is also rejected (E.6.6):** In "special scheme" URLs of browsers (according to
    WHATWG URL) `\` is read as `/`; So `/\evil.example.com` looks like one
    The path is internal, but ``Location: /\evil.example.com'' actually goes to
    `//evil.example.com` — i.e. **offsite** — opens. Before this modification,
    The same mode in `tests/test_auth_next_redirect.py::SafeNextUrlValidationTests`
    It was accepted (a living witness of the hole, not an assumption).
    """
    if not target:
        return False
    from urllib.parse import urlparse
    parsed = urlparse(target)
    # not have scheme, not netloc; and must start with '/' but not '//'
    return (
        not parsed.scheme
        and not parsed.netloc
        and target.startswith("/")
        and not target.startswith("//")
        and "\\" not in target
    )


def _next_url(default_endpoint: str = "dashboard.index") -> str:
    """Get secure URL after login/register.
    Uses the `next' parameter if it is valid, otherwise
    Redirects to the default endpoint.
    """
    target = request.values.get("next", "")
    if _is_safe_next_url(target):
        return target
    return url_for(default_endpoint)


def same_site_next_target():
    """
    `next' value for login page URL — **only the path to this site** (E.6.6 / TD-002).

    Why not `request.url`: that value (1) scheme+host in the 401 response body and in the logs
    reflects, (2) is re-rendered on the login page, and (3) has no guarantees
    `_is_safe_next_url` accept it; That is, the anonymous user sees ``next'' after logging in
    **Ignored**. This helper is the same UX (back to the same page, with query string)
    and the result is either None or something accepted by the same validator.

    The raw (percent-encoded) `query_string' is removed, so the control character or
    newline does not enter the answer/location header from this route.

    The build logic is sitting in `_same_site_next_target(path, raw_query)` rather than without
    request can also be tested (Werkzeug normalizes the raw `/\\...` path, so for
    Testing dangerous mode requires pure function).
    """
    raw_query = (request.query_string or b"").decode("latin-1", "replace")
    return _same_site_next_target(request.path or "/", raw_query)


def _same_site_next_target(path: str, raw_query: str):
    """``(path, query)'' converts raw to `next' of the same site; or None."""
    candidate = f"{path}?{raw_query}" if raw_query else path
    return candidate if _is_safe_next_url(candidate) else None


def login_redirect_url() -> str:
    """`/login' with `next' same site — the only point of making this URL in authentication guards."""
    target = same_site_next_target()
    return url_for("auth.login", next=target) if target else url_for("auth.login")


DIGEST_ABSENCE_HOURS = 12


def _should_show_digest(last_seen_at) -> bool:
    """Return True when the user was effectively absent long enough to show the digest."""

    if not last_seen_at:
        return False
    try:
        from core.time_utils import as_utc_datetime
        delta = datetime.now(timezone.utc) - as_utc_datetime(last_seen_at)
    except Exception:
        return False
    return delta >= timedelta(hours=DIGEST_ABSENCE_HOURS)


def _clean_list(value, *, lower: bool = True):
    """Normalize a list value: strip items and drop empty ones (lower-cased by default)."""
    if not value:
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except Exception:
            return [value.strip().lower() if lower else value.strip()] if value.strip() else []
    if not isinstance(value, (list, tuple, set)):
        value = [value]
    items = []
    for item in value:
        text = str(item).strip()
        if lower:
            text = text.lower()
        if text and text not in items:
            items.append(text)
    return items


def office_for_ip(ip: str) -> str:
    """Return the office name that a printer IP belongs to."""

    ip = (ip or "").strip()
    if not ip:
        return "other"
    for office_id, subnet in settings.OFFICE_SUBNETS.items():
        if subnet and ip.startswith(f"{subnet}."):
            return office_id
    return "other"


def user_allowed_offices(user):
    """Return the list of offices this user may access."""

    return _clean_list(getattr(user, "allowed_offices", []), lower=True)


def user_allowed_modules(user):
    """Return the list of modules this user may access."""

    return _clean_list(getattr(user, "allowed_modules", []), lower=True)


def user_can_access_module(user, module_name: str) -> bool:
    """Return True when the user may access a module."""

    if not user or not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "role", None) == "admin":
        return True
    module_name = str(module_name or "").strip().lower()
    allowed = user_allowed_modules(user)
    return not allowed or module_name in allowed


def user_can_access_office(user, ip: str) -> bool:
    """Return True when the user may access the office of a printer IP."""

    if not user or not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "role", None) == "admin":
        return True
    allowed = user_allowed_offices(user)
    if not allowed:
        return True
    from core import store
    with store.printers_lock:
        configured = next((p for p in store.PRINTERS if p.get("ip") == ip), None)
    if configured and str(configured.get("group") or "").strip().lower() in allowed:
        return True
    office_id = office_for_ip(ip)
    return office_id in allowed


def allowed_printer_ips(user):
    """Return the printer IPs this user may see."""

    if not user or not getattr(user, "is_authenticated", False):
        return []
    if getattr(user, "role", None) == "admin":
        return []
    allowed = set(user_allowed_offices(user))
    if not allowed:
        return []
    from core import store

    with store.printers_lock:
        printers = list(store.PRINTERS)
    allowed_ips = []
    for printer in printers:
        printer_ip = (printer.get("ip") or "").strip()
        if not printer_ip:
            continue
        group_id = str(printer.get("group") or "").strip().lower()
        office_id = office_for_ip(printer_ip)
        if group_id in allowed or office_id in allowed:
            allowed_ips.append(printer_ip)
    return allowed_ips


def role_required(*roles):
    """Decorator factory: allow the view only for users with one of the given roles."""

    def decorator(view):
        """Wrap a view so that only users with one of the given roles can access it."""
        @wraps(view)
        @login_required
        def wrapper(*args, **kwargs):
            """Call the wrapped view when the current user has one of the required roles; otherwise return 403."""
            if not has_role(current_user, *roles):
                abort(403)
            return view(*args, **kwargs)

        return wrapper

    return decorator


def admin_required(view):
    """Decorator: allow the view only for administrators."""

    return role_required("admin")(view)


def users_access_required(view):
    """Allow admins and users-management managers to use the users module."""
    @wraps(view)
    @login_required
    def wrapper(*args, **kwargs):
        """Call the wrapped view for admins and for managers of the users module; deny others."""
        if getattr(current_user, "role", None) == "admin":
            return view(*args, **kwargs)
        if getattr(current_user, "role", None) == "manager" and user_can_access_module(current_user, "users"):
            return view(*args, **kwargs)
        abort(403)
    return wrapper


def _unique_username(base_name: str) -> str:
    """Return a username that is not used yet, based on the given name."""
    cleaned = "".join(ch for ch in base_name.lower() if ch.isalnum()) or "user"
    candidate = cleaned
    suffix = 1
    while User.find_by_identifier(candidate):
        candidate = f"{cleaned}{suffix}"
        suffix += 1
    return candidate


USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{3,32}$")


@auth_bp.route("/api/altcha/challenge", methods=["GET"])
@limiter.limit("60 per minute")
def altcha_challenge():
    """Return a fresh ALTCHA challenge for the login, register and contact widgets."""
    if active_provider() != PROVIDER_ALTCHA:
        abort(404)
    try:
        return jsonify(create_challenge())
    except RuntimeError:
        log.error("ALTCHA challenge requested but ALTCHA_HMAC_SECRET is not set")
        return jsonify({"error": "captcha_not_configured"}), 503


@auth_bp.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute; 30 per 5 minutes", methods=["POST"])
def login():
    """Show the login form and sign the user in."""

    if current_user.is_authenticated:
        return redirect(_next_url())

    error = None
    if request.method == "POST":
        ctx = _audit_context()
        identifier = (request.form.get("identifier") or "").strip()

        # Brute-force checking based on IP/user
        ip_attempts = count_recent_failed_logins(
            ip_address=ctx["ip_address"], minutes=FAILED_ATTEMPT_WINDOW_MINUTES,
        )
        user_attempts = count_recent_failed_logins(
            user_identifier=identifier, minutes=FAILED_ATTEMPT_WINDOW_MINUTES,
        ) if identifier else 0

        if ip_attempts >= MAX_FAILED_ATTEMPTS_PER_IP or user_attempts >= MAX_FAILED_ATTEMPTS_PER_USER:
            log_security_event(
                SecurityEvent.ACCOUNT_LOCKED, severity=Severity.CRITICAL,
                user_identifier=identifier, success=False,
                details=f"Too many failed attempts: ip={ip_attempts}, user={user_attempts}",
                **ctx,
            )
            error = (
                "تعداد تلاش‌های ناموفق از حد مجاز گذشته است. "
                f"لطفاً پس از {FAILED_ATTEMPT_WINDOW_MINUTES} دقیقه دوباره تلاش کنید."
            )
        elif not verify_captcha(request.form, request.remote_addr):
            log_security_event(
                SecurityEvent.SUSPICIOUS_ACTIVITY, severity=Severity.WARNING,
                user_identifier=identifier, success=False,
                details="CAPTCHA verification failed", **ctx,
            )
            error = "کپچا معتبر نیست"
        else:
            password = request.form.get("password") or ""
            user = User.find_by_identifier(identifier)
            if user and user.is_active and user.verify_password(password):
                previous_seen = getattr(user, "last_seen_at", None)
                login_user(user, remember=bool(request.form.get("remember")))
                user.touch_login()
                log_security_event(
                    SecurityEvent.SUCCESSFUL_LOGIN, severity=Severity.INFO,
                    user_identifier=user.username, user_id=user.id,
                    success=True, **ctx,
                )
                flash("با موفقیت وارد شدید", "success")
                show_digest = _should_show_digest(previous_seen)
                user.touch_activity()
                if show_digest:
                    return redirect(url_for("digest.digest_page"))
                return redirect(_next_url())
            # Failed attempt
            log_security_event(
                SecurityEvent.FAILED_LOGIN, severity=Severity.WARNING,
                user_identifier=identifier,
                user_id=user.id if user else None,
                success=False,
                details=(
                    "User not found" if not user
                    else "Inactive user" if not user.is_active
                    else "Invalid password"
                ),
                **ctx,
            )
            error = "نام کاربری/ایمیل یا رمز عبور اشتباه است"

    return render_template(
        "login.html",
        error=error,
        google_enabled=bool(current_app.config.get("GOOGLE_CLIENT_ID") and current_app.config.get("GOOGLE_CLIENT_SECRET")),
        captcha_enabled=captcha_enabled(),
        load_dashboard_scripts=False,
    )


@auth_bp.route("/register", methods=["GET", "POST"])
@limiter.limit("5 per minute; 10 per hour", methods=["POST"])
def register():
    """Show the registration form and create a new account."""

    if current_user.is_authenticated:
        return redirect(_next_url())

    error = None
    # 🔒 If ADMIN_SETUP_TOKEN is set, the form should show the token field
    # (The same condition applied in POST for the first user).
    admin_setup_token_required = bool((os.getenv("ADMIN_SETUP_TOKEN") or "").strip())
    if request.method == "POST":
        if not verify_captcha(request.form, request.remote_addr):
            error = "کپچا معتبر نیست"
        else:
            username = (request.form.get("username") or "").strip()
            email = (request.form.get("email") or "").strip().lower()
            password = request.form.get("password") or ""
            confirm = request.form.get("confirm_password") or ""

            if not username or not email or not password:
                error = "همه فیلدها الزامی هستند"
            elif not USERNAME_RE.fullmatch(username):
                error = "نام کاربری فقط باید با حروف انگلیسی، عدد، نقطه، خط تیره یا زیرخط باشد"
            elif password != confirm:
                error = "رمز عبور و تکرار آن یکسان نیست"
            elif User.find_by_identifier(username):
                error = "نام کاربری قبلاً استفاده شده است"
            elif User.find_by_email(email):
                error = "ایمیل قبلاً ثبت شده است"
            else:
                # Automate: first user = verified admin
                is_first_user = User.total_count() == 0
                # 🔒 Setup Guard: Register if ADMIN_SETUP_TOKEN is set
                # "First user" (which automatically becomes admin) is only possible with the same token.
                # If not set, the previous behavior is preserved (with a warning in the log).
                setup_token = (os.getenv("ADMIN_SETUP_TOKEN") or "").strip()
                if is_first_user and setup_token:
                    provided_token = (request.form.get("admin_setup_token") or "").strip()
                    if not secrets.compare_digest(provided_token, setup_token):
                        log.warning(
                            "ثبت‌نام اولین کاربر رد شد: ADMIN_SETUP_TOKEN نامعتبر (ip=%s)",
                            request.remote_addr,
                        )
                        log_security_event(
                            SecurityEvent.ACCOUNT_CREATED, severity=Severity.WARNING,
                            user_identifier=username, success=False,
                            details="invalid_admin_setup_token", **_audit_context(),
                        )
                        return render_template(
                            "register.html",
                            error="توکن راه‌اندازی ادمین نامعتبر است",
                            captcha_enabled=captcha_enabled(),
                            admin_setup_token_required=admin_setup_token_required,
                            load_dashboard_scripts=False,
                        ), 403
                elif is_first_user:
                    log.warning(
                        "⚠ ADMIN_SETUP_TOKEN تنظیم نشده است؛ اولین ثبت‌نام بدون توکن "
                        "به حساب admin تبدیل می‌شود (ip=%s)",
                        request.remote_addr,
                    )
                user_role = "admin" if is_first_user else "viewer"
                user_verified = is_first_user
                user = User.create(username=username, email=email, password=password, role=user_role, is_verified=user_verified)
                if user:
                    login_user(user)
                    user.touch_login()
                    log_security_event(
                        SecurityEvent.ACCOUNT_CREATED, severity=Severity.INFO,
                        user_identifier=user.username, user_id=user.id,
                        success=True, **_audit_context(),
                    )
                    if user.is_verified:
                        flash("ثبت‌نام انجام شد و حساب شما فعال است.", "success")
                    else:
                        flash("ثبت‌نام انجام شد. حساب شما در انتظار تأیید است.", "warning")
                    return redirect(_next_url())
                error = "امکان ایجاد حساب وجود نداشت"

    return render_template(
        "register.html",
        error=error,
        captcha_enabled=captcha_enabled(),
        admin_setup_token_required=admin_setup_token_required,
        load_dashboard_scripts=False,
    )


@auth_bp.route("/forgot-password", methods=["GET", "POST"])
@limiter.limit("3 per minute; 5 per hour", methods=["POST"])
def forgot_password():
    """Show the forgot-password form and send a reset link."""

    message = None
    error = None
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        user = User.find_by_email(email)
        ctx = _audit_context()
        # We always log (successful or not) — for detection of email enumeration attacks
        log_security_event(
            SecurityEvent.PASSWORD_RESET_REQUESTED,
            severity=Severity.INFO,
            user_identifier=email,
            user_id=user.id if user else None,
            success=bool(user),
            details=("Email matched" if user else "No matching email"),
            **ctx,
        )
        if user:
            token = generate_reset_token(user.id, user.email)
            token_hash = hash_token(token)
            expires_at = to_utc_z(datetime.now(timezone.utc) + timedelta(hours=1))
            user.set_reset_token(token_hash, expires_at)
            reset_link = url_for("auth.reset_password", token=token, _external=True)
            text_body = (
                f"برای بازنشانی رمز عبور روی لینک زیر کلیک کنید:\n{reset_link}\n\n"
                "این لینک فقط یکبار و تا ۱ ساعت معتبر است."
            )
            html_body = f"<p>برای بازنشانی رمز عبور روی لینک زیر کلیک کنید:</p><p><a href='{reset_link}'>{reset_link}</a></p><p>این لینک فقط یکبار و تا ۱ ساعت معتبر است.</p>"
            email_sent = send_email("بازنشانی رمز عبور", user.email, text_body, html_body)
            if email_sent:
                message = "لینک بازنشانی رمز عبور با موفقیت به ایمیل شما ارسال شد."
            else:
                error = "ارسال ایمیل با خطا مواجه شد. لطفاً بعدا دوباره تلاشش کنید."
        else:
            error = "ایمیل وارد شده در سیستم موجود نیست."

    return render_template(
        "forgot_password.html",
        message=message,
        error=error,
        load_dashboard_scripts=False,
    )


@auth_bp.route("/reset-password/<token>", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
def reset_password(token):
    """Show the reset form for a token and set the new password."""

    payload = verify_reset_token(token)
    token_hash = hash_token(token)
    user = User.find_by_reset_token_hash(token_hash)
    error = None

    if not payload or not user:
        error = "لینک بازنشانی نامعتبر یا منقضی شده است"
    else:
        expires_at = user.reset_token_expires
        if expires_at:
            try:
                # Phase E.3: Author of the same value (above in the same file) from utc_now_iso
                # uses ⇒ the reader should also be aware of the UTC comparison. already
                # was "naive < naive"; With Z format both sides must be aware or else
                # The comparison throws a TypeError and the valid link is declared "invalid".
                if as_utc_datetime(expires_at) < datetime.now(timezone.utc):
                    error = "لینک بازنشانی منقضی شده است"
            except Exception:
                error = "لینک بازنشانی نامعتبر است"

    if request.method == "POST" and not error:
        password = request.form.get("password") or ""
        confirm = request.form.get("confirm_password") or ""
        if not password:
            error = "رمز عبور الزامی است"
        elif password != confirm:
            error = "رمز عبور و تکرار آن یکسان نیست"
        else:
            if user.set_password(password):
                user.clear_reset_token()
                log_security_event(
                    SecurityEvent.PASSWORD_RESET_COMPLETED, severity=Severity.WARNING,
                    user_identifier=user.username, user_id=user.id,
                    success=True, **_audit_context(),
                )
                flash("رمز عبور با موفقیت تغییر کرد", "success")
                return redirect(url_for("auth.login"))
            error = "امکان تغییر رمز وجود نداشت"

    return render_template(
        "reset_password.html",
        token=token,
        error=error,
        load_dashboard_scripts=False,
    )


@auth_bp.route("/auth/google")
def google_login():
    """Start the Google OAuth sign-in flow."""

    if not hasattr(oauth, "google"):
        flash("ورود با گوگل فعال نشده است", "error")
        return redirect(url_for("auth.login"))
    # nonce to prevent replay attack (OIDC requirement)
    import secrets
    from flask import session
    nonce = secrets.token_urlsafe(32)
    session['oauth_nonce'] = nonce
    redirect_uri = settings.GOOGLE_REDIRECT_URI or url_for("auth.google_callback", _external=True)
    return oauth.google.authorize_redirect(redirect_uri, nonce=nonce)


@auth_bp.route("/auth/google/callback")
def google_callback():
    """Handle the Google OAuth callback and sign the user in."""

    if not hasattr(oauth, "google"):
        flash("ورود با گوگل فعال نشده است", "error")
        return redirect(url_for("auth.login"))
    ctx = _audit_context()
    try:
        # Get the token directly from Google (without JWK verification)
        import requests as _requests
        token_resp = _requests.post(
            "https://oauth2.googleapis.com/token",
            data={
                "code": request.args.get("code", ""),
                "client_id": settings.GOOGLE_CLIENT_ID,
                "client_secret": settings.GOOGLE_CLIENT_SECRET,
                "redirect_uri": settings.GOOGLE_REDIRECT_URI or url_for("auth.google_callback", _external=True),
                "grant_type": "authorization_code",
            },
            timeout=15,
        )
        token_resp.raise_for_status()
        token_data = token_resp.json()
        access_token = token_data.get("access_token")
        if not access_token:
            raise ValueError("No access_token in token response")

        # Get user information from userinfo endpoint (no need for JWK)
        userinfo_resp = _requests.get(
            "https://www.googleapis.com/oauth2/v3/userinfo",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=10,
        )
        userinfo_resp.raise_for_status()
        profile = userinfo_resp.json()
        if not profile.get("email"):
            raise ValueError("No email in Google userinfo response")
    except Exception as e:
        log.exception("OAuth callback error: %s", e)
        log_security_event(
            SecurityEvent.OAUTH_FAILURE, severity=Severity.WARNING,
            success=False, details=str(e), **ctx,
        )
        flash("خطا در ورود با گوگل: " + str(e), "error")
        return redirect(url_for("auth.login"))

    email = (profile.get("email") or "").strip().lower()
    google_id = str(profile.get("sub") or profile.get("id") or "").strip()
    name = (profile.get("name") or profile.get("given_name") or email.split("@")[0] or "user").strip()

    if not email:
        log_security_event(
            SecurityEvent.OAUTH_FAILURE, severity=Severity.WARNING,
            success=False, details="No email in Google profile", **ctx,
        )
        flash("اطلاعات ایمیل از گوگل دریافت نشد", "error")
        return redirect(url_for("auth.login"))

    user = User.find_by_google_id(google_id) if google_id else None
    if not user:
        user = User.find_by_email(email)
    if not user:
        user = User.create(username=_unique_username(name), email=email, google_id=google_id, is_verified=False)
    elif google_id and not user.google_id:
        user.set_google_id(google_id)

    if user:
        previous_seen = getattr(user, "last_seen_at", None)
        login_user(user)
        user.touch_login()
        log_security_event(
            SecurityEvent.OAUTH_LOGIN, severity=Severity.INFO,
            user_identifier=user.username, user_id=user.id,
            success=True, details="Google OAuth", **ctx,
        )
        if user.is_verified:
            flash("با حساب گوگل وارد شدید", "success")
        else:
            flash("حساب شما با گوگل وارد شد اما هنوز در انتظار تأیید ادمین است", "warning")
        show_digest = _should_show_digest(previous_seen)
        user.touch_activity()
        if show_digest:
            return redirect(url_for("digest.digest_page"))
        return redirect(_next_url())

    flash("ورود گوگلی انجام نشد", "error")
    return redirect(url_for("auth.login"))




@auth_bp.route("/logout")
@login_required
def logout():
    """Sign the current user out."""

    user_id = current_user.id
    username = current_user.username
    logout_user()
    log_security_event(
        SecurityEvent.LOGOUT, severity=Severity.INFO,
        user_identifier=username, user_id=user_id, success=True,
        **_audit_context(),
    )
    flash("خروج با موفقیت انجام شد", "success")
    return redirect(url_for("auth.login"))
