"""E-mail sending helpers, mirroring core.sms for the e-mail channel."""

from __future__ import annotations

import re

from config import settings

# Keep the recipient limit in line with SMS so the admin UI behaves consistently.
MAX_RECIPIENTS = 10


def normalize_email(value) -> str | None:
    """Return a validated e-mail address, or None when invalid."""
    if value is None:
        return None
    text = str(value).strip().lower()
    return text if re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", text) else None


def is_configured() -> bool:
    """Return True when SMTP server and username are set."""
    return bool((getattr(settings, "MAIL_SERVER", "") or "").strip()
                and (getattr(settings, "MAIL_USERNAME", "") or "").strip())


def send_email(subject, recipient, text_body, html_body=None):
    """Thin wrapper over utils.send_email (kept for parity with core.sms)."""
    from utils import send_email as _send

    return _send(subject, recipient, text_body, html_body)