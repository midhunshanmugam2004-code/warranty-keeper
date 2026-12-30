import html
import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from app.config import get_settings

logger = logging.getLogger(__name__)


class EmailSendError(RuntimeError):
    """Raised when an email cannot be sent via SMTP."""


def _sanitize_header_value(value: str) -> str:
    """Strip CR/LF characters to prevent email header injection."""
    return value.replace("\r", " ").replace("\n", " ").strip()


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _resolve_smtp_config(smtp_config: dict | None = None) -> dict:
    if smtp_config is not None:
        return smtp_config
    env = get_settings()
    return {
        "smtp_host": env.smtp_host,
        "smtp_port": env.smtp_port,
        "smtp_user": env.smtp_user,
        "smtp_app_password": env.smtp_app_password,
        "smtp_from_name": env.smtp_from_name,
        "smtp_configured": env.smtp_configured,
    }


def build_email_message(
    to_email: str,
    subject: str,
    body_text: str,
    body_html: str | None = None,
    smtp_config: dict | None = None,
) -> EmailMessage:
    """Build an RFC-5322-compliant email with Date, Message-ID, and Reply-To headers."""
    cfg = _resolve_smtp_config(smtp_config)
    smtp_user = cfg.get("smtp_user", "")
    smtp_from_name = cfg.get("smtp_from_name", "Warranty Keeper")
    safe_to = _sanitize_header_value(to_email)
    safe_subject = _sanitize_header_value(subject)
    sender_domain = smtp_user.split("@", 1)[1] if "@" in smtp_user else None

    msg = EmailMessage()
    msg["From"] = formataddr((_sanitize_header_value(smtp_from_name), smtp_user))
    msg["To"] = safe_to
    msg["Reply-To"] = smtp_user
    msg["Subject"] = safe_subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=sender_domain)
    msg.set_content(body_text)
    if body_html:
        msg.add_alternative(body_html, subtype="html")
    return msg


def send_email(
    to_email: str,
    subject: str,
    body_text: str,
    body_html: str | None = None,
    smtp_config: dict | None = None,
) -> None:
    """Send an email through SMTP using STARTTLS with verified TLS and an app password."""
    cfg = _resolve_smtp_config(smtp_config)
    if not cfg.get("smtp_configured"):
        raise EmailSendError(
            "SMTP email is not configured yet. Open Settings in the app (or set SMTP_USER and SMTP_APP_PASSWORD in .env)."
        )

    msg = build_email_message(to_email, subject, body_text, body_html, smtp_config=cfg)
    tls_context = ssl.create_default_context()

    try:
        with smtplib.SMTP(cfg["smtp_host"], int(cfg["smtp_port"]), timeout=20) as server:
            server.ehlo()
            server.starttls(context=tls_context)
            server.ehlo()
            server.login(cfg["smtp_user"], cfg["smtp_app_password"])
            server.send_message(msg)
        logger.info("Email sent to %s (subject=%r)", _sanitize_header_value(to_email), _sanitize_header_value(subject))
    except (smtplib.SMTPException, OSError) as exc:
        logger.error("Failed to send email to %s: %s", _sanitize_header_value(to_email), exc)
        raise EmailSendError(f"SMTP error: {exc}") from exc


def send_password_reset_code_email(
    to_email: str,
    code: str,
    expire_minutes: int,
    smtp_config: dict | None = None,
) -> None:
    subject = "Reset your Warranty Keeper password"
    body_text = (
        f"Hi,\n\n"
        f"Someone requested a password reset for your Warranty Keeper account.\n"
        f"Your 6-digit reset code is {code}.\n\n"
        f"This code expires in {expire_minutes} minutes.\n"
        f"If you did not request a reset, you can safely ignore this message — your password has not changed.\n\n"
        f"Thanks,\n"
        f"Warranty Keeper\n"
    )
    body_html = (
        "<!doctype html><html><body style='font-family: Arial, sans-serif; color: #1e293b; line-height: 1.5;'>"
        "<div style='max-width: 480px; margin: 0 auto; padding: 16px;'>"
        "<p>Hi,</p>"
        "<p>Someone requested a password reset for your Warranty Keeper account.</p>"
        "<p>Your 6-digit reset code is:</p>"
        f"<p style='font-size: 26px; letter-spacing: 5px; font-weight: 700; color: #0f172a; "
        f"background: #f1f5f9; padding: 12px 18px; display: inline-block; border-radius: 8px; margin: 8px 0;'>{_esc(code)}</p>"
        f"<p>This code expires in <strong>{_esc(expire_minutes)} minutes</strong>.</p>"
        "<p style='color: #64748b; font-size: 13px;'>If you did not request a reset, ignore this message — your password has not changed.</p>"
        "<p>Thanks,<br>Warranty Keeper</p>"
        "</div></body></html>"
    )
    send_email(to_email, subject, body_text, body_html, smtp_config=smtp_config)


def send_warranty_reminder_email(
    to_email: str,
    item_name: str,
    expiry_date: str,
    days_left: int,
    purchase_date: str,
    warranty_months: int,
    reminder_window: int | None = None,
    smtp_config: dict | None = None,
) -> None:
    if days_left > 0:
        timing = f"expires in {days_left} day{'s' if days_left != 1 else ''}"
    elif days_left == 0:
        timing = "expires today"
    else:
        overdue = abs(days_left)
        timing = f"expired {overdue} day{'s' if overdue != 1 else ''} ago"

    prefix = f"{reminder_window}-day warranty reminder" if reminder_window else "Warranty reminder"
    subject = f"{prefix}: {item_name} {timing}"
    body_text = (
        f"Hi,\n\n"
        f"This is a friendly {prefix.lower()} from Warranty Keeper.\n\n"
        f"Item: {item_name}\n"
        f"Purchase date: {purchase_date}\n"
        f"Warranty length: {warranty_months} months\n"
        f"Expiry date: {expiry_date} ({timing})\n\n"
        f"Open Warranty Keeper on your device if you need to view or download the bill.\n\n"
        f"Thanks,\n"
        f"Warranty Keeper\n"
    )
    body_html = (
        "<!doctype html><html><body style='font-family: Arial, sans-serif; color: #1e293b; line-height: 1.5;'>"
        "<div style='max-width: 520px; margin: 0 auto; padding: 16px;'>"
        "<p>Hi,</p>"
        f"<p>This is a friendly {_esc(prefix.lower())} that your warranty for <strong>{_esc(item_name)}</strong> {_esc(timing)}.</p>"
        "<table style='border-collapse: collapse; margin: 14px 0; font-size: 14px;'>"
        f"<tr><td style='padding: 6px 14px 6px 0; color: #64748b;'>Purchase date</td><td>{_esc(purchase_date)}</td></tr>"
        f"<tr><td style='padding: 6px 14px 6px 0; color: #64748b;'>Warranty length</td><td>{_esc(warranty_months)} months</td></tr>"
        f"<tr><td style='padding: 6px 14px 6px 0; color: #64748b;'>Expiry date</td><td><strong>{_esc(expiry_date)}</strong></td></tr>"
        "</table>"
        "<p style='color: #64748b; font-size: 13px;'>Open Warranty Keeper on your device if you need to view or download the bill.</p>"
        "<p>Thanks,<br>Warranty Keeper</p>"
        "</div></body></html>"
    )
    send_email(to_email, subject, body_text, body_html, smtp_config=smtp_config)


def send_test_email(to_email: str, smtp_config: dict | None = None, reminder_days_str: str = "30, 7") -> None:
    subject = "Warranty Keeper test email"
    body_text = (
        f"Hi,\n\n"
        f"Your Warranty Keeper email settings are working!\n"
        f"Expiry reminders will be sent to {to_email} before expiry ({reminder_days_str} days before).\n\n"
        f"Thanks,\n"
        f"Warranty Keeper\n"
    )
    body_html = (
        "<!doctype html><html><body style='font-family: Arial, sans-serif; color: #1e293b; line-height: 1.5;'>"
        "<div style='max-width: 480px; margin: 0 auto; padding: 16px;'>"
        "<p>Hi,</p>"
        "<p>Your <strong>Warranty Keeper</strong> email settings are working!</p>"
        f"<p>Expiry reminders will be sent to <strong>{_esc(to_email)}</strong> "
        f"(<strong>{_esc(reminder_days_str)}</strong> days before expiry).</p>"
        "<p>Thanks,<br>Warranty Keeper</p>"
        "</div></body></html>"
    )
    send_email(to_email, subject, body_text, body_html, smtp_config=smtp_config)
