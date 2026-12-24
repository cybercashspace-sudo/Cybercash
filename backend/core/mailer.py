import logging
import re
import asyncio
import hashlib
from html import escape
from email.utils import formataddr
import uuid
from typing import List

import httpx
from fastapi_mail import ConnectionConfig, FastMail, MessageSchema
from pydantic import EmailStr

from backend.core.config import settings
from core.message_sanitizer import sanitize_backend_message

logger = logging.getLogger(__name__)
_RESEND_API_URL = "https://api.resend.com/emails"
_RESEND_MAX_ATTEMPTS = 2
_BRAND_NAME = "CYBER CASH"
_BRAND_MARKER = "<!-- cyber-cash-branded-email-v1 -->"


def _brand_email(subject: str, body: str) -> tuple[str, str]:
    """Apply the shared brand wrapper once to every outgoing HTML email."""
    clean_subject = sanitize_backend_message(subject, fallback="CYBER CASH account notification")
    if re.search(r"cyber\s*cash", clean_subject, flags=re.IGNORECASE):
        clean_subject = re.sub(r"cyber\s*cash", _BRAND_NAME, clean_subject, flags=re.IGNORECASE)
    else:
        clean_subject = f"{_BRAND_NAME} | {clean_subject}"

    html_body = str(body or "")
    if _BRAND_MARKER in html_body:
        return clean_subject, html_body

    logo_url = escape(str(settings.MAIL_LOGO_URL or "").strip(), quote=True)
    logo = (
        f'<img src="{logo_url}" width="48" height="48" alt="CYBER CASH" '
        'style="display:block;width:48px;height:48px;object-fit:contain;border:0;">'
        if logo_url
        else '<span style="font-size:24px;font-weight:700;color:#ffffff;">CC</span>'
    )
    branded_body = f"""{_BRAND_MARKER}
<!doctype html>
<html lang="en">
  <head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
  <body style="margin:0;padding:24px 12px;background:#f3f6f8;font-family:Arial,Helvetica,sans-serif;color:#18212b;">
    <table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" style="max-width:600px;margin:0 auto;background:#ffffff;border:1px solid #e3e9ed;border-radius:14px;overflow:hidden;">
      <tr><td style="padding:20px 24px;background:#092f2b;">
        <table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>
          <td style="padding-right:12px;vertical-align:middle;">{logo}</td>
          <td style="vertical-align:middle;font-size:20px;font-weight:700;letter-spacing:.4px;color:#ffffff;">CYBER CASH</td>
        </tr></table>
      </td></tr>
      <tr><td style="padding:26px 24px;font-size:15px;line-height:1.6;">{html_body}</td></tr>
      <tr><td style="padding:16px 24px;border-top:1px solid #e8edef;color:#64727c;font-size:12px;line-height:1.5;">
        CYBER CASH - Secure digital finance<br>Automated message - please do not reply.
      </td></tr>
    </table>
  </body>
</html>"""
    return clean_subject, branded_body


async def _send_with_resend(
    subject: str,
    recipients: list[str],
    body: str,
    *,
    idempotency_key: str | None = None,
) -> dict:
    sender_email = str(settings.MAIL_FROM or "").strip()
    sender = formataddr((_BRAND_NAME, sender_email)) if sender_email else ""
    payload = {
        "from": sender,
        "to": recipients,
        "subject": subject,
        "html": body,
    }
    # Reuse one key across retries so a timeout cannot create duplicate messages.
    stable_key = (
        hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()
        if idempotency_key
        else str(uuid.uuid4())
    )
    headers = {
        "Authorization": f"Bearer {settings.RESEND_API_KEY}",
        "Content-Type": "application/json",
        "Idempotency-Key": stable_key,
    }
    # Keep the user-facing OTP request bounded even when the provider is slow.
    timeout = httpx.Timeout(min(settings.MAIL_TIMEOUT_SECONDS, 5))

    for attempt in range(_RESEND_MAX_ATTEMPTS):
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(_RESEND_API_URL, json=payload, headers=headers)
            if response.is_success:
                return {"status": "queued", "provider": "resend"}
            if response.status_code not in {408, 429} and response.status_code < 500:
                logger.warning("Email provider rejected a message (status_code=%s)", response.status_code)
                return {"status": "error", "provider": "email", "detail": "Email is temporarily unavailable. Please try again shortly."}
            logger.warning("Email provider temporarily unavailable (status_code=%s)", response.status_code)
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            logger.warning("Email provider request failed (error_type=%s)", type(exc).__name__)

        if attempt + 1 < _RESEND_MAX_ATTEMPTS:
            await asyncio.sleep(0.2)

    return {"status": "error", "provider": "email", "detail": "Email is temporarily unavailable. Please try again shortly."}

def _connection_config() -> ConnectionConfig:
    mail_password = settings.MAIL_PASSWORD
    if str(settings.MAIL_SERVER or "").strip().lower() == "smtp.gmail.com":
        if hasattr(mail_password, "get_secret_value"):
            mail_password = mail_password.get_secret_value()
        # Google displays app passwords in groups; SMTP expects the raw code.
        mail_password = "".join(str(mail_password or "").split())

    return ConnectionConfig(
        MAIL_USERNAME=settings.MAIL_USERNAME,
        MAIL_PASSWORD=mail_password,
        MAIL_FROM=settings.MAIL_FROM,
        MAIL_PORT=settings.MAIL_PORT,
        MAIL_SERVER=settings.MAIL_SERVER,
        MAIL_FROM_NAME=_BRAND_NAME,
        MAIL_STARTTLS=True,
        MAIL_SSL_TLS=False,
        USE_CREDENTIALS=True,
        TIMEOUT=settings.MAIL_TIMEOUT_SECONDS,
    )


async def send_email(
    subject: str,
    recipients: List[EmailStr],
    body: str,
    *,
    idempotency_key: str | None = None,
) -> dict:
    recipient_list = []
    seen = set()
    for recipient in recipients:
        normalized = str(recipient or "").strip().lower()
        if not normalized or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", normalized):
            continue
        if normalized not in seen:
            seen.add(normalized)
            recipient_list.append(normalized)
    if not recipient_list:
        return {"status": "error", "provider": "email", "detail": "No email recipient provided."}

    subject, body = _brand_email(subject, body)

    if settings.MAIL_PROVIDER == "resend" and not (settings.RESEND_API_KEY and settings.MAIL_FROM):
        logger.error("Resend email provider is selected but its required settings are missing.")
        return {
            "status": "error",
            "provider": "email",
            "detail": "Email is temporarily unavailable. Please try again shortly.",
        }

    if settings.RESEND_API_KEY and settings.MAIL_FROM:
        try:
            return await _send_with_resend(
                subject,
                recipient_list,
                body,
                idempotency_key=idempotency_key,
            )
        except Exception as exc:
            logger.warning("Email provider request failed (error_type=%s)", type(exc).__name__)
            return {"status": "error", "provider": "email", "detail": "Email is temporarily unavailable. Please try again shortly."}

    if not all((settings.MAIL_USERNAME, settings.MAIL_PASSWORD, settings.MAIL_FROM, settings.MAIL_SERVER)):
        return {"status": "error", "provider": "email", "detail": "Email is temporarily unavailable. Please try again shortly."}

    try:
        message = MessageSchema(
            subject=subject,
            recipients=recipient_list,
            body=body,
            subtype="html",
        )

        fm = FastMail(_connection_config())
        await fm.send_message(message)
        return {"status": "queued", "provider": "email"}
    except Exception as exc:
        logger.warning(
            "Email delivery failed (subject=%s, recipient_count=%s, error_type=%s)",
            subject,
            len(recipient_list),
            type(exc).__name__,
        )
        return {"status": "error", "provider": "email", "detail": "Email is temporarily unavailable. Please try again shortly."}
