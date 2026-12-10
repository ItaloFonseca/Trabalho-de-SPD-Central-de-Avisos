import logging
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from sqlalchemy import select, update

from app.config import INSTAGRAM_GRAPH_API_VERSION, INSTAGRAM_PAGE_ACCESS_TOKEN, INSTAGRAM_PUBLIC_BASE_URL, INSTAGRAM_USER_ID
from app.database import Base, SessionLocal, engine
from app.models import InstagramPublishTask, SocialGenerationJob, SocialImage

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("spd.instagram_worker")
logging.getLogger("httpx").setLevel(logging.WARNING)


def claim_next_task():
    with SessionLocal.begin() as db:
        task_id = db.scalar(select(InstagramPublishTask.id).where(InstagramPublishTask.status == "pending").order_by(InstagramPublishTask.id).limit(1))
        if task_id is None:
            return None
        result = db.execute(update(InstagramPublishTask).where(InstagramPublishTask.id == task_id, InstagramPublishTask.status == "pending").values(status="processing", attempts=InstagramPublishTask.attempts + 1, last_error=None))
        return task_id if result.rowcount == 1 else None


def process_task(task_id):
    with SessionLocal() as db:
        task = db.get(InstagramPublishTask, task_id)
        job = db.get(SocialGenerationJob, task.social_job_id) if task else None
        image = db.scalar(select(SocialImage).where(SocialImage.job_id == job.id)) if job else None
        message = (job.instagram_text or "").strip() if job else ""
    if not all((INSTAGRAM_USER_ID, INSTAGRAM_PAGE_ACCESS_TOKEN, INSTAGRAM_PUBLIC_BASE_URL)):
        raise ValueError("Configure INSTAGRAM_USER_ID, INSTAGRAM_PAGE_ACCESS_TOKEN e INSTAGRAM_PUBLIC_BASE_URL no worker.")
    if not message or not image:
        raise ValueError("Instagram exige mensagem e imagem aprovada.")
    image_url = f"{INSTAGRAM_PUBLIC_BASE_URL}/public/social-images/{image.filename}"
    base = f"https://graph.facebook.com/{INSTAGRAM_GRAPH_API_VERSION}"
    headers = {"Authorization": f"Bearer {INSTAGRAM_PAGE_ACCESS_TOKEN}"}
    timeout = httpx.Timeout(90, connect=15)
    with httpx.Client(timeout=timeout, headers=headers) as client:
        created = client.post(f"{base}/{INSTAGRAM_USER_ID}/media", data={"image_url": image_url, "caption": message})
        created.raise_for_status()
        container_id = created.json().get("id")
        if not container_id:
            raise RuntimeError("Instagram não retornou o identificador do container de mídia.")
        # Aguarda o fetch/processamento da imagem pela Meta antes de publicar.
        for _ in range(24):
            state = client.get(f"{base}/{container_id}", params={"fields": "status_code"})
            state.raise_for_status()
            status = state.json().get("status_code")
            if status == "FINISHED":
                break
            if status == "ERROR":
                raise RuntimeError("Instagram não conseguiu processar a imagem do comunicado.")
            time.sleep(5)
        else:
            raise TimeoutError("Instagram demorou demais para processar a imagem.")
        published = client.post(f"{base}/{INSTAGRAM_USER_ID}/media_publish", data={"creation_id": container_id})
        published.raise_for_status()
        post_id = str(published.json().get("id") or "")
    if not post_id:
        raise RuntimeError("Instagram não retornou o identificador da publicação.")
    with SessionLocal.begin() as db:
        task = db.get(InstagramPublishTask, task_id)
        if task:
            task.status, task.post_id, task.sent_at, task.last_error = "sent", post_id, datetime.now(timezone.utc), None
    logger.info("Tarefa Instagram %s publicada (media_id=%s).", task_id, post_id)


def main():
    Base.metadata.create_all(bind=engine)
    with SessionLocal.begin() as db:
        db.execute(update(InstagramPublishTask).where(InstagramPublishTask.status == "processing").values(status="failed", last_error="O worker foi interrompido durante o envio. Confira o perfil antes de tentar novamente."))
    logger.info("Worker do Instagram iniciado; aguardando publicações aprovadas.")
    while True:
        task_id = claim_next_task()
        if task_id is None:
            time.sleep(1)
            continue
        try:
            process_task(task_id)
        except Exception as exc:
            error = str(exc).replace(INSTAGRAM_PAGE_ACCESS_TOKEN, "[token oculto]") if INSTAGRAM_PAGE_ACCESS_TOKEN else str(exc)
            logger.error("Falha na tarefa Instagram %s: %s", task_id, error)
            with SessionLocal.begin() as db:
                task = db.get(InstagramPublishTask, task_id)
                if task:
                    task.status, task.last_error = "failed", error[:1000]


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        logger.info("Worker do Instagram encerrado.")
