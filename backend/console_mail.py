"""console_mail.py — SMTP sending and retrying email outbox for the console."""

import smtplib
import ssl
from email.message import EmailMessage
from typing import Callable

from console_store import ConsoleStore


def _clean(value: str) -> str:
    return str(value or "").replace("\r", "").replace("\n", "").strip()


def send_smtp(
    settings: dict,
    password: str,
    recipients: list[str],
    subject: str,
    body: str,
) -> None:
    host = _clean(settings.get("host", ""))
    if not host:
        raise RuntimeError("SMTP host is not set")
    port = int(settings.get("port") or 587)
    user = _clean(settings.get("user", ""))
    from_address = _clean(settings.get("from_address", "")) or user
    if not from_address:
        raise RuntimeError("SMTP from address is not set")
    clean_recipients = [_clean(r) for r in recipients if _clean(r)]
    if not clean_recipients:
        raise RuntimeError("SMTP recipients are not set")

    message = EmailMessage()
    message["From"] = from_address
    message["To"] = ", ".join(clean_recipients)
    message["Subject"] = _clean(subject)
    message.set_content(body or "")

    context = ssl.create_default_context()
    if bool(settings.get("use_ssl", False)):
        server: smtplib.SMTP = smtplib.SMTP_SSL(
            host, port, timeout=15, context=context
        )
    else:
        server = smtplib.SMTP(host, port, timeout=15)
    try:
        if not bool(settings.get("use_ssl", False)) and bool(settings.get("use_tls", True)):
            server.starttls(context=context)
        if user and password:
            server.login(user, password)
        server.send_message(message, from_address, clean_recipients)
    finally:
        try:
            server.quit()
        except Exception:
            pass


def process_email_outbox(
    store: ConsoleStore,
    sender: Callable[[dict, str, list[str], str, str], None] = send_smtp,
    max_attempts: int = 8,
) -> dict:
    settings = store.get_smtp_settings()
    if not settings.get("enabled") or not settings.get("host"):
        return {"sent": 0, "failed": 0, "skipped": True}
    password = store.get_smtp_password()
    due = store.get_due_emails(limit=20)
    sent = 0
    failed = 0
    for item in due:
        try:
            sender(
                settings,
                password,
                item["recipients"],
                item["subject"],
                item["body"],
            )
            store.mark_email_sent(item["id"])
            sent += 1
        except Exception as exc:
            store.mark_email_failed(item["id"], str(exc), max_attempts=max_attempts)
            failed += 1
    return {"sent": sent, "failed": failed, "skipped": False}
