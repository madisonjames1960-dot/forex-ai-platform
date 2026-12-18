"""Sends account emails through Resend (https://resend.com). The API key never leaves the server."""
import logging

import httpx

from app.core.config import get_settings

log = logging.getLogger("email")


class EmailError(Exception):
    pass


def ready() -> bool:
    return bool(get_settings().resend_api_key)


def app_url() -> str:
    s = get_settings()
    url = s.app_url or s.frontend_origins.split(",")[0]
    return url.strip().rstrip("/")


def send(to: str, subject: str, text: str) -> None:
    s = get_settings()
    if not s.resend_api_key:
        raise EmailError("Email is not set up on the server.")
    try:
        r = httpx.post("https://api.resend.com/emails", timeout=15,
                       headers={"Authorization": f"Bearer {s.resend_api_key}"},
                       json={"from": s.email_from, "to": [to], "subject": subject, "text": text})
    except httpx.HTTPError as e:
        raise EmailError(f"Could not reach the email service: {type(e).__name__}")
    if r.status_code >= 300:
        log.warning("resend refused email: %s %s", r.status_code, r.text[:300])
        raise EmailError("The email service refused the message.")
