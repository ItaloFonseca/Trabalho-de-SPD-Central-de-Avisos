import logging
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from sqlalchemy import select, update

from app.config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
from app.database import Base, SessionLocal, engine
from app.models import SocialGenerationJob, SocialImage, TelegramPublishTask

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("spd.telegram_worker")
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
IMAGE_DIR = Path(__file__).resolve().parent / "uploads" / "social"


def claim_next_task() -> int | None:
    with SessionLocal.begin() as db:
        task_id = db.scalar(
            select(TelegramPublishTask.id)
            .where(TelegramPublishTask.status == "pending")
            .order_by(TelegramPublishTask.id)
            .limit(1)
        )
        if task_id is None:
            return None
        result = db.execute(
            update(TelegramPublishTask)
            .where(TelegramPublishTask.id == task_id, TelegramPublishTask.status == "pending")
            .values(
                status="processing",
                attempts=TelegramPublishTask.attempts + 1,
                last_error=None,
            )
        )
        return task_id if result.rowcount == 1 else None


def process_task(task_id: int) -> None:
    with SessionLocal() as db:
        task = db.get(TelegramPublishTask, task_id)
        job = db.get(SocialGenerationJob, task.social_job_id) if task else None
        image = db.scalar(select(SocialImage).where(SocialImage.job_id == job.id)) if job else None
        message = (job.instagram_text or "").strip() if job else ""
        image_path = IMAGE_DIR / image.filename if image else None
        image_type = image.content_type if image else None
        image_name = image.filename if image else None

    if not task or not job or not message:
        raise ValueError("A tarefa ou o rascunho não foi encontrado, ou o texto está vazio.")
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        raise ValueError("Configure TELEGRAM_BOT_TOKEN e TELEGRAM_CHAT_ID no ambiente do worker.")
    if image_path and not image_path.is_file():
        raise ValueError("O arquivo de imagem do rascunho não foi encontrado.")

    endpoint = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/"
    timeout = httpx.Timeout(60.0, connect=15.0)
    if image_path:
        if len(message) > 1024:
            raise ValueError("O texto excede o limite de 1.024 caracteres para legenda de foto no Telegram.")
        with image_path.open("rb") as photo_file:
            response = httpx.post(
                endpoint + "sendPhoto",
                data={"chat_id": TELEGRAM_CHAT_ID, "caption": message},
                files={"photo": (image_name, photo_file, image_type or "application/octet-stream")},
                timeout=timeout,
            )
    else:
        if len(message) > 4096:
            raise ValueError("O texto excede o limite de 4.096 caracteres por mensagem no Telegram.")
        response = httpx.post(
            endpoint + "sendMessage",
            data={"chat_id": TELEGRAM_CHAT_ID, "text": message},
            timeout=timeout,
        )

    response.raise_for_status()
    result = response.json()
    if not result.get("ok"):
        raise RuntimeError(result.get("description", "Telegram recusou a publicação."))
    message_id = str(result["result"]["message_id"])
    with SessionLocal.begin() as db:
        task = db.get(TelegramPublishTask, task_id)
        if task:
            task.status = "sent"
            task.telegram_message_id = message_id
            task.sent_at = datetime.now(timezone.utc)
            task.last_error = None
    logger.info("Tarefa Telegram %s enviada com sucesso (message_id=%s).", task_id, message_id)


def main() -> None:
    Base.metadata.create_all(bind=engine)
    with SessionLocal.begin() as db:
        db.execute(
            update(TelegramPublishTask)
            .where(TelegramPublishTask.status == "processing")
            .values(
                status="failed",
                last_error=(
                    "O worker foi interrompido durante o envio. Confira o canal antes de "
                    "tentar novamente para evitar uma publicação duplicada."
                ),
            )
        )
    logger.info("Worker do Telegram iniciado; aguardando publicações aprovadas.")
    while True:
        task_id = claim_next_task()
        if task_id is None:
            time.sleep(1)
            continue
        try:
            process_task(task_id)
        except Exception as exc:
            safe_error = str(exc)
            if TELEGRAM_BOT_TOKEN:
                safe_error = safe_error.replace(TELEGRAM_BOT_TOKEN, "[token oculto]")
            logger.error("Falha ao publicar a tarefa %s no Telegram: %s", task_id, safe_error)
            with SessionLocal.begin() as db:
                task = db.get(TelegramPublishTask, task_id)
                if task:
                    task.status = "failed"
                    task.last_error = safe_error[:1000]


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        logger.info("Worker do Telegram encerrado.")
