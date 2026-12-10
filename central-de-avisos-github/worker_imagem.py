import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select, update

from app.database import Base, SessionLocal, engine
from app.image_ai import (
    ImageGeneratorNotConfigured,
    build_image_prompt,
    compose_notice_graphic,
    generate_image,
)
from app.models import ImageGenerationTask, Notice, SocialGenerationJob, SocialImage

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("spd.image_worker")
MAX_ATTEMPTS = 3
RETRY_BASE_DELAY_SECONDS = 30
IMAGE_DIR = Path(__file__).resolve().parent / "uploads" / "social"


def claim_next_task() -> int | None:
    with SessionLocal.begin() as db:
        task_id = db.scalar(
            select(ImageGenerationTask.id)
            .where(ImageGenerationTask.status == "pending")
            .order_by(ImageGenerationTask.id)
            .limit(1)
        )
        if task_id is None:
            return None
        result = db.execute(
            update(ImageGenerationTask)
            .where(ImageGenerationTask.id == task_id, ImageGenerationTask.status == "pending")
            .values(status="processing", attempts=ImageGenerationTask.attempts + 1, last_error=None)
        )
        return task_id if result.rowcount == 1 else None


def process_task(task_id: int) -> bool:
    with SessionLocal() as db:
        task = db.get(ImageGenerationTask, task_id)
        if task is None:
            return True
        social_job = db.get(SocialGenerationJob, task.social_job_id)
        notice = db.get(Notice, social_job.notice_id) if social_job else None
        if social_job is None or notice is None:
            task.status = "failed"
            task.last_error = "Aviso de origem não encontrado."
            db.commit()
            return True
        title = notice.title
        publication_text = (social_job.instagram_text or "").strip()
        if social_job.status != "completed" or not publication_text:
            task.status = "failed"
            task.last_error = "A mensagem da publicação precisa estar pronta antes de gerar a imagem."
            db.commit()
            return True

    try:
        prompt = build_image_prompt(publication_text)
        generated_image = generate_image(prompt)
        try:
            image_bytes = compose_notice_graphic(generated_image, publication_text)
        except ValueError as exc:
            with SessionLocal.begin() as db:
                task = db.get(ImageGenerationTask, task_id)
                if task:
                    task.status = "failed"
                    task.last_error = str(exc)[:1000]
            logger.error("Imagem recebida, mas não foi possível montar a arte da tarefa %s: %s", task_id, exc)
            return True
    except ImageGeneratorNotConfigured as exc:
        with SessionLocal.begin() as db:
            task = db.get(ImageGenerationTask, task_id)
            if task:
                task.status = "failed"
                task.last_error = str(exc)
        logger.error("Tarefa de imagem %s: %s", task_id, exc)
        return True
    except Exception as exc:
        logger.exception("Falha na geração da imagem da tarefa %s", task_id)
        with SessionLocal.begin() as db:
            task = db.get(ImageGenerationTask, task_id)
            if task:
                task.last_error = str(exc)[:1000]
                task.status = "pending" if task.attempts < MAX_ATTEMPTS else "failed"
        return False

    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid4().hex}.jpg"
    new_path = IMAGE_DIR / filename
    new_path.write_bytes(image_bytes)
    old_path: Path | None = None
    try:
        with SessionLocal.begin() as db:
            task = db.get(ImageGenerationTask, task_id)
            if task is None:
                new_path.unlink(missing_ok=True)
                return True
            task.prompt = prompt
            task.status = "completed"
            task.completed_at = datetime.now(timezone.utc)
            task.last_error = None
            existing = db.scalar(
                select(SocialImage).where(SocialImage.job_id == task.social_job_id)
            )
            if existing:
                old_path = IMAGE_DIR / existing.filename
                existing.filename = filename
                existing.content_type = "image/jpeg"
            else:
                db.add(SocialImage(
                    job_id=task.social_job_id,
                    filename=filename,
                    content_type="image/jpeg",
                ))
        if old_path and old_path != new_path:
            old_path.unlink(missing_ok=True)
    except Exception:
        new_path.unlink(missing_ok=True)
        raise

    logger.info("Imagem gerada para a tarefa %s (aviso %s).", task_id, title)
    return True


def main() -> None:
    Base.metadata.create_all(bind=engine)
    with SessionLocal.begin() as db:
        db.execute(
            update(ImageGenerationTask)
            .where(ImageGenerationTask.status == "processing")
            .values(status="pending")
        )
    logger.info("Worker de imagens iniciado; aguardando tarefas.")
    while True:
        task_id = claim_next_task()
        if task_id is None:
            time.sleep(1)
            continue
        if not process_task(task_id):
            with SessionLocal() as db:
                task = db.get(ImageGenerationTask, task_id)
                attempts = task.attempts if task else 1
            delay = min(RETRY_BASE_DELAY_SECONDS * (2 ** max(attempts - 1, 0)), 300)
            logger.info("Nova tentativa da imagem %s em %s segundos.", task_id, delay)
            time.sleep(delay)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        logger.info("Worker de imagens encerrado.")
