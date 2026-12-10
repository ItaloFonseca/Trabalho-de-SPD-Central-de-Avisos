import logging
import smtplib
from datetime import datetime, timezone
from email.message import EmailMessage

from sqlalchemy import select

from app.config import (
    SMTP_FROM,
    SMTP_HOST,
    SMTP_PASSWORD,
    SMTP_PORT,
    SMTP_USE_TLS,
    SMTP_USER,
)
from app.database import SessionLocal
from app.models import Notification


logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 3


def send_notification(notification_id: int) -> bool:
    """Sends one pending notification. Returns True on sent/simulated success."""
    db = SessionLocal()
    try:
        notification = db.scalar(
            select(Notification).where(Notification.id == notification_id)
        )
        if notification is None or notification.status in ("sent", "simulated"):
            return True

        notification.status = "sending"
        notification.attempts += 1
        db.commit()

        message = EmailMessage()
        message["Subject"] = f"Aviso acadêmico: {notification.notice.title}"
        message["From"] = SMTP_FROM
        message["To"] = notification.recipient.email
        message.set_content(
            f"Olá, {notification.recipient.name}.\n\n"
            f"{notification.notice.title}\n\n{notification.notice.body}\n"
        )

        try:
            if SMTP_HOST:
                with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=10) as smtp:
                    if SMTP_USE_TLS:
                        smtp.starttls()
                    if SMTP_USER:
                        smtp.login(SMTP_USER, SMTP_PASSWORD)
                    smtp.send_message(message)
                notification.status = "sent"
                notification.sent_at = datetime.now(timezone.utc)
                notification.last_error = None
            else:
                # Modo local: exibe a mensagem no terminal do worker sem enviar pela internet.
                logger.info(
                    "E-MAIL SIMULADO | Para: %s | Assunto: %s\n%s",
                    notification.recipient.email,
                    message["Subject"],
                    message.get_content(),
                )
                notification.status = "simulated"
                notification.sent_at = datetime.now(timezone.utc)
                notification.last_error = None
            db.commit()
            return True
        except Exception as exc:
            notification.last_error = str(exc)[:2000]
            if notification.attempts >= MAX_ATTEMPTS:
                notification.status = "failed"
                logger.error("Notificação %s falhou após %s tentativas", notification_id, MAX_ATTEMPTS)
            else:
                notification.status = "pending"
                logger.warning(
                    "Notificação %s falhou na tentativa %s/%s: %s",
                    notification_id,
                    notification.attempts,
                    MAX_ATTEMPTS,
                    exc,
                )
            db.commit()
            return False
    finally:
        db.close()
