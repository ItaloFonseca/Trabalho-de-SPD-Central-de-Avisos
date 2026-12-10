import logging
import time

from sqlalchemy import select, update

from app.database import Base, SessionLocal, engine
from app.models import Notice, SocialGenerationJob
from app.social_ai import GeminiNotConfigured, generate_publication_message


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
logger = logging.getLogger("spd.ai_worker")
MAX_ATTEMPTS = 3
RETRY_BASE_DELAY_SECONDS = 30


def claim_next_job() -> int | None:
    with SessionLocal.begin() as db:
        job_id = db.scalar(
            select(SocialGenerationJob.id)
            .where(SocialGenerationJob.status == "pending")
            .order_by(SocialGenerationJob.id)
            .limit(1)
        )
        if job_id is None:
            return None

        result = db.execute(
            update(SocialGenerationJob)
            .where(
                SocialGenerationJob.id == job_id,
                SocialGenerationJob.status == "pending",
            )
            .values(
                status="processing",
                attempts=SocialGenerationJob.attempts + 1,
                last_error=None,
            )
        )
        return job_id if result.rowcount == 1 else None


def process_job(job_id: int) -> bool:
    with SessionLocal() as db:
        job = db.get(SocialGenerationJob, job_id)
        if job is None:
            return True
        notice = db.get(Notice, job.notice_id)
        if notice is None:
            job.status = "failed"
            job.last_error = "Aviso de origem não encontrado."
            db.commit()
            return True
        title, body = notice.title, notice.body

    try:
        message = generate_publication_message(title, body)
    except GeminiNotConfigured:
        message = "GEMINI_API_KEY não foi configurada no processo do worker."
        logger.error("Tarefa %s: %s", job_id, message)
        with SessionLocal.begin() as db:
            job = db.get(SocialGenerationJob, job_id)
            if job:
                job.status = "failed"
                job.last_error = message
        return True
    except Exception as exc:
        logger.exception("Falha ao gerar rascunhos para a tarefa %s", job_id)
        with SessionLocal.begin() as db:
            job = db.get(SocialGenerationJob, job_id)
            if job:
                job.last_error = str(exc)[:1000]
                job.status = "pending" if job.attempts < MAX_ATTEMPTS else "failed"
        return False

    with SessionLocal.begin() as db:
        job = db.get(SocialGenerationJob, job_id)
        if job:
            job.instagram_text = message
            job.status = "completed"
            job.last_error = None
    logger.info("Mensagem institucional gerada para o aviso %s (tarefa %s).", title, job_id)
    return True


def main() -> None:
    Base.metadata.create_all(bind=engine)
    with SessionLocal.begin() as db:
        # Recoloca tarefas interrompidas em processamento na fila ao reiniciar o worker.
        db.execute(
            update(SocialGenerationJob)
            .where(SocialGenerationJob.status == "processing")
            .values(status="pending")
        )

    logger.info("Worker de IA iniciado; aguardando tarefas institucionais.")
    while True:
        job_id = claim_next_job()
        if job_id is None:
            time.sleep(1)
            continue
        if not process_job(job_id):
            with SessionLocal() as db:
                job = db.get(SocialGenerationJob, job_id)
                attempts = job.attempts if job else 1
            delay = min(RETRY_BASE_DELAY_SECONDS * (2 ** max(attempts - 1, 0)), 300)
            logger.info("Nova tentativa da tarefa %s em %s segundos.", job_id, delay)
            time.sleep(delay)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        logger.info("Worker de IA encerrado.")
