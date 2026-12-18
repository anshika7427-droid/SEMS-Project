import asyncio
import html
import logging
import smtplib
import ssl
from email.message import EmailMessage

import httpx

from app.config import (
    BREVO_API_KEY,
    EMAIL_FROM,
    EMAIL_FROM_NAME,
    PASSWORD_RESET_EXPIRY_SECONDS,
    SMTP_HOST,
    SMTP_PASSWORD,
    SMTP_PORT,
    SMTP_USER,
)

logger = logging.getLogger("email_service")


async def _send_via_brevo(to_email: str, subject: str, html_body: str, text_body: str) -> bool:
    """Send through Brevo's HTTPS API (works on hosts that block SMTP ports, e.g. Render free tier)."""
    payload = {
        "sender": {"name": EMAIL_FROM_NAME, "email": EMAIL_FROM},
        "to": [{"email": to_email}],
        "subject": subject,
        "htmlContent": html_body,
        "textContent": text_body,
    }
    headers = {"api-key": BREVO_API_KEY, "accept": "application/json", "content-type": "application/json"}
    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.post("https://api.brevo.com/v3/smtp/email", json=payload, headers=headers)
    if response.status_code >= 400:
        logger.error(f"Brevo API error {response.status_code}: {response.text}")
        return False
    return True


def _send_via_smtp_blocking(to_email: str, subject: str, html_body: str, text_body: str) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"{EMAIL_FROM_NAME} <{EMAIL_FROM or SMTP_USER}>"
    msg["To"] = to_email
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")

    context = ssl.create_default_context()
    if SMTP_PORT == 465:
        with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=context, timeout=15) as server:
            server.login(SMTP_USER, SMTP_PASSWORD)
            server.send_message(msg)
    else:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as server:
            server.starttls(context=context)
            server.login(SMTP_USER, SMTP_PASSWORD)
            server.send_message(msg)


async def send_email(to_email: str, subject: str, html_body: str, text_body: str) -> bool:
    """Send an email using whichever provider is configured. Never raises; returns True on success."""
    try:
        if BREVO_API_KEY and EMAIL_FROM:
            return await _send_via_brevo(to_email, subject, html_body, text_body)

        if SMTP_HOST and SMTP_USER and SMTP_PASSWORD:
            await asyncio.to_thread(_send_via_smtp_blocking, to_email, subject, html_body, text_body)
            return True

        # Development fallback: no email provider configured -> print the message in the terminal
        logger.warning(
            "No email provider configured (set BREVO_API_KEY + EMAIL_FROM, or SMTP_*). "
            f"Email NOT sent. To: {to_email} | Subject: {subject}\n{text_body}"
        )
        return False
    except Exception as e:
        logger.error(f"Failed to send email to {to_email}: {e}")
        return False


async def send_password_reset_email(to_email: str, name: str, reset_link: str) -> bool:
    minutes = max(1, PASSWORD_RESET_EXPIRY_SECONDS // 60)
    safe_name = html.escape(name or "there")
    safe_link = html.escape(reset_link, quote=True)

    subject = "Reset your SEMS password"
    text_body = (
        f"Hi {name or 'there'},\n\n"
        f"We received a request to reset your SEMS password. Open this link to choose a new one "
        f"(valid for {minutes} minutes):\n\n{reset_link}\n\n"
        "If you didn't request this, you can safely ignore this email. Your password won't change."
    )
    html_body = f"""
    <div style="font-family:Arial,sans-serif;max-width:520px;margin:auto;padding:24px;color:#181c1f">
      <h2 style="margin:0 0 16px">Reset your password</h2>
      <p>Hi {safe_name},</p>
      <p>We received a request to reset your SEMS password. Click the button below to choose a new one.
         This link is valid for {minutes} minutes and can be used only once.</p>
      <p style="margin:28px 0">
        <a href="{safe_link}" style="background:#0050cb;color:#fff;padding:12px 24px;border-radius:10px;text-decoration:none;font-weight:bold">
          Reset password
        </a>
      </p>
      <p style="font-size:13px;color:#555">Or paste this link into your browser:<br>{safe_link}</p>
      <p style="font-size:13px;color:#555">If you didn't request this, you can safely ignore this email.</p>
    </div>
    """
    return await send_email(to_email, subject, html_body, text_body)
