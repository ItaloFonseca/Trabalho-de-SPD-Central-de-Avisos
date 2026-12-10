import logging
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from sqlalchemy import select, update

from app.config import FACEBOOK_GRAPH_API_VERSION, FACEBOOK_PAGE_ACCESS_TOKEN, FACEBOOK_PAGE_ID
from app.database import Base, SessionLocal, engine
from app.models import FacebookPublishTask, SocialGenerationJob, SocialImage

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("spd.facebook_worker")
logging.getLogger("httpx").setLevel(logging.WARNING)
IMAGE_DIR = Path(__file__).resolve().parent / "uploads" / "social"


def raise_meta_error(response):
    if not response.is_error:
        return
    try:
        error = response.json().get("error", {})
        detail = error.get("message", "Resposta de erro sem mensagem.")
        code = error.get("code")
        subcode = error.get("error_subcode")
        kind = error.get("type")
        metadata = ", ".join(
            f"{key}={value}" for key, value in (("type", kind), ("code", code), ("subcode", subcode)) if value is not None
        )
        if metadata:
            detail = f"{detail} ({metadata})"
    except (ValueError, AttributeError, TypeError):
        detail = response.text[:500] or "Resposta de erro sem corpo."
    raise RuntimeError(f"Meta Graph API retornou HTTP {response.status_code}: {detail}")


def claim_next_task():
    with SessionLocal.begin() as db:
        task_id = db.scalar(select(FacebookPublishTask.id).where(FacebookPublishTask.status == "pending").order_by(FacebookPublishTask.id).limit(1))
        if task_id is None:
            return None
        result = db.execute(update(FacebookPublishTask).where(FacebookPublishTask.id == task_id, FacebookPublishTask.status == "pending").values(status="processing", attempts=FacebookPublishTask.attempts + 1, last_error=None))
        return task_id if result.rowcount == 1 else None


def process_task(task_id):
    with SessionLocal() as db:
        task = db.get(FacebookPublishTask, task_id)
        job = db.get(SocialGenerationJob, task.social_job_id) if task else None
        image = db.scalar(select(SocialImage).where(SocialImage.job_id == job.id)) if job else None
        message = (job.instagram_text or "").strip() if job else ""
        image_path = IMAGE_DIR / image.filename if image else None
    if not FACEBOOK_PAGE_ID or not FACEBOOK_PAGE_ACCESS_TOKEN:
        raise ValueError("Configure FACEBOOK_PAGE_ID e FACEBOOK_PAGE_ACCESS_TOKEN no worker.")
    if not message:
        raise ValueError("O texto do rascunho está vazio ou não foi encontrado.")
    api = f"https://graph.facebook.com/{FACEBOOK_GRAPH_API_VERSION}/{FACEBOOK_PAGE_ID}"
    data = {"access_token": FACEBOOK_PAGE_ACCESS_TOKEN}
    timeout = httpx.Timeout(90, connect=15)
    if image_path:
        if not image_path.is_file():
            raise ValueError("O arquivo de imagem não foi encontrado.")
        data["caption"] = message
        data["published"] = "true"
        with image_path.open("rb") as photo:
            response = httpx.post(api + "/photos", data=data, files={"source": (image_path.name, photo, image.content_type)}, timeout=timeout)
    else:
        data["message"] = message
        response = httpx.post(api + "/feed", data=data, timeout=timeout)
    raise_meta_error(response)
    post_id = str(response.json().get("post_id") or response.json().get("id") or "")
    if not post_id:
        raise RuntimeError("A Meta não retornou o identificador da publicação.")
    with SessionLocal.begin() as db:
        task = db.get(FacebookPublishTask, task_id)
        if task:
            task.status, task.post_id, task.sent_at, task.last_error = "sent", post_id, datetime.now(timezone.utc), None
    logger.info("Tarefa Facebook %s publicada (post_id=%s).", task_id, post_id)


def main():
    Base.metadata.create_all(bind=engine)
    with SessionLocal.begin() as db:
        db.execute(update(FacebookPublishTask).where(FacebookPublishTask.status == "processing").values(status="failed", last_error="O worker foi interrompido durante o envio. Confira a Página antes de tentar novamente."))
    logger.info("Worker do Facebook iniciado; aguardando publicações aprovadas.")
    while True:
        task_id = claim_next_task()
        if task_id is None:
            time.sleep(1)
            continue
        try:
            process_task(task_id)
        except Exception as exc:
            error = str(exc).replace(FACEBOOK_PAGE_ACCESS_TOKEN, "[token oculto]") if FACEBOOK_PAGE_ACCESS_TOKEN else str(exc)
            logger.error("Falha na tarefa Facebook %s: %s", task_id, error)
            with SessionLocal.begin() as db:
                task = db.get(FacebookPublishTask, task_id)
                if task:
                    task.status, task.last_error = "failed", error[:1000]


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        logger.info("Worker do Facebook encerrado.")
