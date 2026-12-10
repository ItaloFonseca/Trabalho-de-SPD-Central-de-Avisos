import logging
import time

from sqlalchemy import select

from app.database import Base, SessionLocal, engine
from app.models import Notification
from app.tasks import send_notification


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
logger = logging.getLogger("spd.worker")


def main() -> None:
    Base.metadata.create_all(bind=engine)
    # Uma interrupção durante o envio não deve deixar tarefas presas indefinidamente.
    with SessionLocal() as db:
        db.query(Notification).filter(Notification.status == "sending").update(
            {Notification.status: "pending"}
        )
        db.commit()

    logger.info("Worker de notificações iniciado; aguardando tarefas.")
    while True:
        with SessionLocal() as db:
            notification_id = db.scalar(
                select(Notification.id)
                .where(Notification.status == "pending")
                .order_by(Notification.id)
                .limit(1)
            )
        if notification_id is None:
            time.sleep(1)
            continue

        succeeded = send_notification(notification_id)
        if not succeeded:
            # Pequena espera antes de buscar novamente a notificação que falhou.
            time.sleep(5)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        logger.info("Worker encerrado.")
