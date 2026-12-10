import logging
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload
from starlette.middleware.sessions import SessionMiddleware

from app.config import (FACEBOOK_GRAPH_API_VERSION, FACEBOOK_PAGE_ACCESS_TOKEN, FACEBOOK_PAGE_ID,
                        INSTAGRAM_PAGE_ACCESS_TOKEN, INSTAGRAM_GRAPH_API_VERSION, INSTAGRAM_PUBLIC_BASE_URL,
                        INSTAGRAM_USER_ID, SESSION_SECRET)
from app.config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
from app.database import Base, SessionLocal, engine
from app.models import (
    ClassGroup,
    Enrollment,
    FacebookPublishTask,
    ImageGenerationTask,
    InstagramPublishTask,
    Notice,
    Notification,
    SocialGenerationJob,
    SocialImage,
    TelegramPublishTask,
    TeachingAssignment,
    User,
)
from app.seed import seed_demo_data
from app.security import verify_password

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
templates = Jinja2Templates(directory="app/templates")
SOCIAL_IMAGE_DIR = Path(__file__).resolve().parent.parent / "uploads" / "social"
MAX_SOCIAL_IMAGE_BYTES = 8 * 1024 * 1024


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        seed_demo_data(db)
    yield


app = FastAPI(title="Central de Avisos Acadêmicos", lifespan=lifespan)
app.add_middleware(
    SessionMiddleware,
    secret_key=SESSION_SECRET,
    session_cookie="spd_session",
    same_site="lax",
    https_only=False,  # habilitar HTTPS e cookies seguros em implantação pública
)
app.mount("/static", StaticFiles(directory="app/static"), name="static")


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def current_user(request: Request, db: Session) -> User | None:
    user_id = request.session.get("user_id")
    if not user_id:
        return None
    return db.get(User, user_id)


def require_user(request: Request, db: Session) -> User:
    user = current_user(request, db)
    if user is None:
        raise HTTPException(status_code=401, detail="Faça login para continuar.")
    return user


def visible_notices(
    db: Session, user: User, *, origin: str | None = None, exclude_own: bool = False
) -> list[Notice]:
    query = select(Notice).options(joinedload(Notice.author), joinedload(Notice.class_group))
    if user.role == "secretaria":
        query = query.where(Notice.kind == "institucional")
    elif user.role == "aluno":
        class_ids = select(Enrollment.class_group_id).where(Enrollment.student_id == user.id)
        query = query.where(
            (Notice.kind == "institucional")
            | ((Notice.kind == "turma") & Notice.class_group_id.in_(class_ids))
        )
    elif user.role == "professor":
        class_ids = select(TeachingAssignment.class_group_id).where(
            TeachingAssignment.teacher_id == user.id
        )
        query = query.where(
            (Notice.kind == "institucional")
            | ((Notice.kind == "turma") & Notice.class_group_id.in_(class_ids))
        )
    if origin in {"institucional", "turma"} and user.role == "aluno":
        query = query.where(Notice.kind == origin)
    if exclude_own and user.role in {"secretaria", "professor"}:
        query = query.where(Notice.author_id != user.id)
    result = db.scalars(
        query.order_by(Notice.created_at.desc(), Notice.id.desc()).limit(100)
    )
    return list(result)


@app.get("/", response_class=HTMLResponse)
def home(request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if user is None:
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={"user": None, "error": request.query_params.get("error")},
        )

    classes: list[ClassGroup] = []
    if user.role == "professor":
        classes = list(
            db.scalars(
                select(ClassGroup)
                .join(TeachingAssignment)
                .where(TeachingAssignment.teacher_id == user.id)
                .order_by(ClassGroup.code)
            )
        )
    selected_origin = request.query_params.get("origem", "todas")
    if selected_origin not in {"todas", "institucional", "turma"}:
        selected_origin = "todas"
    published_notices = (
        list(
            db.scalars(
                select(Notice)
                .options(joinedload(Notice.author), joinedload(Notice.class_group))
                .where(Notice.author_id == user.id)
                .order_by(Notice.created_at.desc(), Notice.id.desc())
                .limit(100)
            )
        )
        if user.role in {"secretaria", "professor"}
        else []
    )
    notices = visible_notices(
        db,
        user,
        origin=selected_origin if selected_origin != "todas" else None,
        exclude_own=True,
    )
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "user": user,
            "classes": classes,
            "notices": notices,
            "published_notices": published_notices,
            "selected_origin": selected_origin,
        },
    )


@app.get("/secretaria/avisos/{notice_id}/publicacao", response_class=HTMLResponse)
def social_draft_page(
    notice_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    user = require_user(request, db)
    if user.role != "secretaria":
        raise HTTPException(status_code=403, detail="Somente a secretaria pode ver os rascunhos de redes sociais.")
    notice = db.scalar(
        select(Notice)
        .options(joinedload(Notice.author))
        .where(Notice.id == notice_id, Notice.author_id == user.id, Notice.kind == "institucional")
    )
    if notice is None:
        raise HTTPException(status_code=404, detail="Aviso nÃ£o encontrado.")
    job = db.scalar(
        select(SocialGenerationJob)
        .options(joinedload(SocialGenerationJob.image))
        .where(SocialGenerationJob.notice_id == notice.id)
    )
    image_task = db.scalar(
        select(ImageGenerationTask)
        .where(ImageGenerationTask.social_job_id == job.id)
        .order_by(ImageGenerationTask.id.desc())
        .limit(1)
    ) if job else None
    telegram_task = db.scalar(
        select(TelegramPublishTask).where(TelegramPublishTask.social_job_id == job.id)
    ) if job else None
    facebook_task = db.scalar(select(FacebookPublishTask).where(FacebookPublishTask.social_job_id == job.id)) if job else None
    instagram_task = db.scalar(select(InstagramPublishTask).where(InstagramPublishTask.social_job_id == job.id)) if job else None
    return templates.TemplateResponse(
        request=request,
        name="social_draft.html",
        context={
            "user": user,
            "notice": notice,
            "job": job,
            "image_task": image_task,
            "telegram_task": telegram_task,
            "facebook_task": facebook_task,
            "instagram_task": instagram_task,
            "saved": request.query_params.get("salvo") == "1",
        },
    )


@app.get("/api/social-jobs/{job_id}/status")
def social_job_status(job_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    job = require_secretary_social_job(job_id, user, db)
    image_task = db.scalar(
        select(ImageGenerationTask)
        .where(ImageGenerationTask.social_job_id == job.id)
        .order_by(ImageGenerationTask.id.desc())
        .limit(1)
    )
    image = db.scalar(select(SocialImage).where(SocialImage.job_id == job.id))
    telegram_task = db.scalar(
        select(TelegramPublishTask).where(TelegramPublishTask.social_job_id == job.id)
    )
    facebook_task = db.scalar(select(FacebookPublishTask).where(FacebookPublishTask.social_job_id == job.id))
    instagram_task = db.scalar(select(InstagramPublishTask).where(InstagramPublishTask.social_job_id == job.id))
    return {
        "status": job.status,
        "message": job.instagram_text,
        "error": job.last_error,
        "attempts": job.attempts,
        "image_status": image_task.status if image_task else None,
        "image_error": image_task.last_error if image_task else None,
        "image_attempts": image_task.attempts if image_task else 0,
        "has_image": image is not None and (SOCIAL_IMAGE_DIR / image.filename).is_file(),
        "image_url": f"/api/social-jobs/{job.id}/image?v={image.filename}" if image else None,
        "telegram_status": telegram_task.status if telegram_task else None,
        "telegram_error": telegram_task.last_error if telegram_task else None,
        "telegram_sent_at": telegram_task.sent_at.isoformat() if telegram_task and telegram_task.sent_at else None,
        "telegram_ready": bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID),
        "facebook_status": facebook_task.status if facebook_task else None,
        "facebook_error": facebook_task.last_error if facebook_task else None,
        "facebook_sent_at": facebook_task.sent_at.isoformat() if facebook_task and facebook_task.sent_at else None,
        "facebook_ready": bool(FACEBOOK_PAGE_ID and FACEBOOK_PAGE_ACCESS_TOKEN),
        "instagram_status": instagram_task.status if instagram_task else None,
        "instagram_error": instagram_task.last_error if instagram_task else None,
        "instagram_sent_at": instagram_task.sent_at.isoformat() if instagram_task and instagram_task.sent_at else None,
        "instagram_ready": bool(INSTAGRAM_USER_ID and INSTAGRAM_PAGE_ACCESS_TOKEN and INSTAGRAM_PUBLIC_BASE_URL),
    }


def require_secretary_social_job(job_id: int, user: User, db: Session) -> SocialGenerationJob:
    if user.role != "secretaria":
        raise HTTPException(status_code=403, detail="Somente a secretaria pode acessar esses rascunhos.")
    job = db.scalar(
        select(SocialGenerationJob)
        .join(Notice)
        .where(SocialGenerationJob.id == job_id, Notice.author_id == user.id)
    )
    if job is None:
        raise HTTPException(status_code=404, detail="Rascunho nÃ£o encontrado.")
    return job


def ensure_telegram_not_locked(job: SocialGenerationJob, db: Session) -> None:
    task = db.scalar(
        select(TelegramPublishTask).where(TelegramPublishTask.social_job_id == job.id)
    )
    if task and task.status in {"pending", "processing", "sent"}:
        raise HTTPException(
            status_code=409,
            detail="O rascunho está na fila, em publicação ou já foi enviado ao Telegram.",
        )
    for model, channel in ((FacebookPublishTask, "Facebook"), (InstagramPublishTask, "Instagram")):
        task = db.scalar(select(model).where(model.social_job_id == job.id))
        if task and task.status in {"pending", "processing", "sent"}:
            raise HTTPException(status_code=409, detail=f"O rascunho está na fila, em publicação ou já foi enviado ao {channel}.")


@app.post("/api/social-jobs/{job_id}/instagram")
def save_instagram_draft(
    job_id: int,
    request: Request,
    instagram_text: str = Form(),
    db: Session = Depends(get_db),
):
    user = require_user(request, db)
    job = require_secretary_social_job(job_id, user, db)
    ensure_telegram_not_locked(job, db)
    if job.status != "completed":
        raise HTTPException(status_code=409, detail="A legenda ainda não está pronta para edição.")
    edited_text = instagram_text.strip()
    if not edited_text:
        raise HTTPException(status_code=422, detail="O texto da publicação não pode ficar vazio.")
    job.instagram_text = edited_text
    notice_id = job.notice_id
    db.commit()
    return RedirectResponse(
        f"/secretaria/avisos/{notice_id}/publicacao?salvo=1",
        status_code=303,
    )


@app.post("/login")
def login(
    request: Request,
    email: str = Form(),
    password: str = Form(),
    db: Session = Depends(get_db),
):
    normalized_email = email.strip().lower()
    user = db.scalar(select(User).where(User.email == normalized_email))
    if user is None or not verify_password(password, user.password_hash):
        return RedirectResponse("/?error=Credenciais%20inv%C3%A1lidas", status_code=303)
    request.session.clear()
    request.session["user_id"] = user.id
    return RedirectResponse("/", status_code=303)


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/", status_code=303)


@app.get("/api/me")
def api_me(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    return {"id": user.id, "name": user.name, "email": user.email, "role": user.role}


@app.get("/api/classes")
def api_classes(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    if user.role == "professor":
        rows = db.scalars(
            select(ClassGroup)
            .join(TeachingAssignment)
            .where(TeachingAssignment.teacher_id == user.id)
            .order_by(ClassGroup.code)
        )
    elif user.role == "secretaria":
        rows = db.scalars(select(ClassGroup).order_by(ClassGroup.code))
    else:
        rows = db.scalars(
            select(ClassGroup)
            .join(Enrollment)
            .where(Enrollment.student_id == user.id)
            .order_by(ClassGroup.code)
        )
    return [{"id": row.id, "code": row.code, "name": row.name} for row in rows]


@app.get("/api/notices")
def api_notices(request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    return [
        {
            "id": notice.id,
            "title": notice.title,
            "body": notice.body,
            "kind": notice.kind,
            "author": notice.author.name,
            "class": notice.class_group.name if notice.class_group else None,
            "created_at": notice.created_at.isoformat(),
        }
        for notice in visible_notices(db, user)
    ]


@app.post("/api/notices", status_code=201)
def create_notice(
    request: Request,
    title: str = Form(),
    body: str = Form(),
    kind: str = Form(),
    class_group_id: int | None = Form(default=None),
    db: Session = Depends(get_db),
):
    user = require_user(request, db)
    title, body = title.strip(), body.strip()
    if not title or not body:
        raise HTTPException(status_code=422, detail="Título e conteúdo são obrigatórios.")

    if kind == "institucional":
        if user.role != "secretaria":
            raise HTTPException(status_code=403, detail="Somente a secretaria publica avisos institucionais.")
        if class_group_id is not None:
            raise HTTPException(status_code=422, detail="Aviso institucional não tem turma específica.")
        recipients = list(
            db.scalars(select(User).where(User.role.in_(["aluno", "professor"])))
        )
    elif kind == "turma":
        if user.role != "professor":
            raise HTTPException(status_code=403, detail="Somente professores publicam avisos de turma.")
        if class_group_id is None:
            raise HTTPException(status_code=422, detail="Selecione uma turma.")
        assignment = db.scalar(
            select(TeachingAssignment).where(
                TeachingAssignment.teacher_id == user.id,
                TeachingAssignment.class_group_id == class_group_id,
            )
        )
        if assignment is None:
            raise HTTPException(status_code=403, detail="Você não tem acesso a essa turma.")
        recipients = list(
            db.scalars(
                select(User)
                .join(Enrollment)
                .where(Enrollment.class_group_id == class_group_id)
            )
        )
    else:
        raise HTTPException(status_code=422, detail="Tipo de aviso inválido.")

    notice = Notice(
        title=title,
        body=body,
        kind=kind,
        author_id=user.id,
        class_group_id=class_group_id,
    )
    db.add(notice)
    db.flush()
    if kind == "institucional":
        db.add(SocialGenerationJob(notice_id=notice.id, status="pending"))
    notifications = [
        Notification(notice_id=notice.id, recipient_id=recipient.id)
        for recipient in recipients
    ]
    db.add_all(notifications)
    db.commit()

    logger.info("Aviso %s publicado; %s notificações aguardam o worker", notice.id, len(notifications))

    if request.headers.get("accept", "").startswith("text/html"):
        return RedirectResponse("/#meus-avisos", status_code=303)
    return {"id": notice.id, "notifications_created": len(notifications)}


@app.post("/api/social-jobs/{job_id}/retry")
def retry_social_job(
    job_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    user = require_user(request, db)
    job = require_secretary_social_job(job_id, user, db)
    if job.status != "failed":
        raise HTTPException(status_code=409, detail="Somente tarefas com falha podem ser repetidas.")
    notice_id = job.notice_id
    job.status = "pending"
    job.attempts = 0
    job.last_error = None
    db.commit()
    return RedirectResponse(f"/secretaria/avisos/{notice_id}/publicacao", status_code=303)


@app.post("/api/social-jobs/{job_id}/publish-telegram")
def enqueue_telegram_publication(
    job_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    user = require_user(request, db)
    job = require_secretary_social_job(job_id, user, db)
    if job.status != "completed" or not (job.instagram_text or "").strip():
        raise HTTPException(status_code=409, detail="A mensagem precisa estar pronta antes da publicação.")
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        raise HTTPException(status_code=503, detail="Configure TELEGRAM_BOT_TOKEN e TELEGRAM_CHAT_ID antes de publicar.")
    active_image_task = db.scalar(
        select(ImageGenerationTask.id).where(
            ImageGenerationTask.social_job_id == job.id,
            ImageGenerationTask.status.in_(["pending", "processing"]),
        )
    )
    if active_image_task:
        raise HTTPException(status_code=409, detail="Aguarde a geração da imagem terminar antes da publicação.")
    image = db.scalar(select(SocialImage).where(SocialImage.job_id == job.id))
    text_length = len(job.instagram_text.strip())
    limit = 1024 if image else 4096
    if text_length > limit:
        raise HTTPException(
            status_code=422,
            detail=f"O texto tem {text_length} caracteres. O limite do Telegram é {limit} "
            + ("quando acompanha uma imagem." if image else "para mensagem de texto."),
        )
    task = db.scalar(
        select(TelegramPublishTask).where(TelegramPublishTask.social_job_id == job.id)
    )
    if task is None:
        task = TelegramPublishTask(social_job_id=job.id, status="pending")
        db.add(task)
    elif task.status in {"pending", "processing"}:
        raise HTTPException(status_code=409, detail="A publicação já está na fila ou em andamento.")
    elif task.status == "sent":
        raise HTTPException(status_code=409, detail="Esta mensagem já foi enviada ao Telegram.")
    else:
        task.status = "pending"
        task.attempts = 0
        task.last_error = None
        task.telegram_message_id = None
        task.sent_at = None
    db.commit()
    return RedirectResponse(f"/secretaria/avisos/{job.notice_id}/publicacao?telegram=na-fila", status_code=303)


def enqueue_meta_publication(channel: str, job_id: int, request: Request, db: Session):
    user = require_user(request, db)
    job = require_secretary_social_job(job_id, user, db)
    if job.status != "completed" or not (job.instagram_text or "").strip():
        raise HTTPException(status_code=409, detail="A mensagem precisa estar pronta antes da publicação.")
    active_image_task = db.scalar(select(ImageGenerationTask.id).where(
        ImageGenerationTask.social_job_id == job.id,
        ImageGenerationTask.status.in_(["pending", "processing"]),
    ))
    if active_image_task:
        raise HTTPException(status_code=409, detail="Aguarde a geração da imagem terminar.")
    image = db.scalar(select(SocialImage).where(SocialImage.job_id == job.id))
    if channel == "instagram":
        task_model = InstagramPublishTask
        ready = INSTAGRAM_USER_ID and INSTAGRAM_PAGE_ACCESS_TOKEN and INSTAGRAM_PUBLIC_BASE_URL
        if not ready:
            raise HTTPException(status_code=503, detail="Configure INSTAGRAM_USER_ID, INSTAGRAM_PAGE_ACCESS_TOKEN e INSTAGRAM_PUBLIC_BASE_URL no servidor e no worker.")
        if not image:
            raise HTTPException(status_code=409, detail="O Instagram exige uma imagem. Anexe ou gere uma imagem antes de publicar.")
    else:
        task_model = FacebookPublishTask
        ready = FACEBOOK_PAGE_ID and FACEBOOK_PAGE_ACCESS_TOKEN
        if not ready:
            raise HTTPException(status_code=503, detail="Configure FACEBOOK_PAGE_ID e FACEBOOK_PAGE_ACCESS_TOKEN no servidor e no worker.")
    task = db.scalar(select(task_model).where(task_model.social_job_id == job.id))
    if task is None:
        task = task_model(social_job_id=job.id, status="pending")
        db.add(task)
    elif task.status in {"pending", "processing"}:
        raise HTTPException(status_code=409, detail="A publicação já está na fila ou em andamento.")
    elif task.status == "sent":
        raise HTTPException(status_code=409, detail="Esta mensagem já foi publicada nesse canal.")
    else:
        task.status, task.attempts, task.last_error, task.post_id, task.sent_at = "pending", 0, None, None, None
    db.commit()
    return RedirectResponse(f"/secretaria/avisos/{job.notice_id}/publicacao?{channel}=na-fila", status_code=303)


@app.post("/api/social-jobs/{job_id}/publish-facebook")
def enqueue_facebook_publication(job_id: int, request: Request, db: Session = Depends(get_db)):
    return enqueue_meta_publication("facebook", job_id, request, db)


@app.post("/api/social-jobs/{job_id}/publish-instagram")
def enqueue_instagram_publication(job_id: int, request: Request, db: Session = Depends(get_db)):
    return enqueue_meta_publication("instagram", job_id, request, db)


@app.post("/api/social-jobs/{job_id}/generate-image")
def enqueue_image_generation(
    job_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    user = require_user(request, db)
    job = require_secretary_social_job(job_id, user, db)
    ensure_telegram_not_locked(job, db)
    if job.status != "completed":
        raise HTTPException(status_code=409, detail="A mensagem precisa estar pronta antes de gerar a imagem.")
    active_task = db.scalar(
        select(ImageGenerationTask.id).where(
            ImageGenerationTask.social_job_id == job.id,
            ImageGenerationTask.status.in_(["pending", "processing"]),
        )
    )
    if active_task:
        raise HTTPException(status_code=409, detail="Já existe uma geração de imagem em andamento.")
    task = ImageGenerationTask(social_job_id=job.id, status="pending")
    db.add(task)
    db.commit()
    return RedirectResponse(
        f"/secretaria/avisos/{job.notice_id}/publicacao?imagem=na-fila",
        status_code=303,
    )


@app.post("/api/social-jobs/{job_id}/image")
async def upload_social_image(
    job_id: int,
    request: Request,
    image: UploadFile = File(),
    db: Session = Depends(get_db),
):
    user = require_user(request, db)
    job = require_secretary_social_job(job_id, user, db)
    ensure_telegram_not_locked(job, db)
    if job.status != "completed":
        raise HTTPException(status_code=409, detail="A legenda precisa estar pronta antes de anexar a imagem.")
    active_image_task = db.scalar(
        select(ImageGenerationTask.id).where(
            ImageGenerationTask.social_job_id == job.id,
            ImageGenerationTask.status.in_(["pending", "processing"]),
        )
    )
    if active_image_task:
        raise HTTPException(status_code=409, detail="Aguarde a geração de imagem terminar antes de anexar outra.")
    content = await image.read(MAX_SOCIAL_IMAGE_BYTES + 1)
    if len(content) > MAX_SOCIAL_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="A imagem deve ter no m\u00e1ximo 8 MB.")
    signatures = (
        ("image/jpeg", ".jpg", content.startswith(b"\xff\xd8\xff")),
        ("image/png", ".png", content.startswith(b"\x89PNG\r\n\x1a\n")),
        ("image/webp", ".webp", content.startswith(b"RIFF") and content[8:12] == b"WEBP"),
    )
    image_format = next((item for item in signatures if item[2]), None)
    if image_format is None:
        raise HTTPException(status_code=415, detail="Use uma imagem JPG, PNG ou WebP v\u00e1lida.")

    content_type, extension, _ = image_format
    notice_id = job.notice_id
    filename = f"{uuid4().hex}{extension}"
    SOCIAL_IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    new_path = SOCIAL_IMAGE_DIR / filename
    new_path.write_bytes(content)
    old_path: Path | None = None
    try:
        existing = db.scalar(select(SocialImage).where(SocialImage.job_id == job_id))
        if existing:
            old_path = SOCIAL_IMAGE_DIR / existing.filename
            existing.filename = filename
            existing.content_type = content_type
        else:
            db.add(SocialImage(job_id=job_id, filename=filename, content_type=content_type))
        db.commit()
    except Exception:
        new_path.unlink(missing_ok=True)
        raise
    if old_path and old_path != new_path:
        old_path.unlink(missing_ok=True)
    return RedirectResponse(f"/secretaria/avisos/{notice_id}/publicacao", status_code=303)


@app.post("/api/social-jobs/{job_id}/image/delete")
def delete_social_image(job_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_user(request, db)
    job = require_secretary_social_job(job_id, user, db)
    ensure_telegram_not_locked(job, db)
    active_image_task = db.scalar(
        select(ImageGenerationTask.id).where(
            ImageGenerationTask.social_job_id == job.id,
            ImageGenerationTask.status.in_(["pending", "processing"]),
        )
    )
    if active_image_task:
        raise HTTPException(status_code=409, detail="Aguarde a geração de imagem terminar antes de excluir a imagem.")
    image = db.scalar(select(SocialImage).where(SocialImage.job_id == job.id))
    if image:
        path = SOCIAL_IMAGE_DIR / image.filename
        db.delete(image)
        db.commit()
        path.unlink(missing_ok=True)
    return RedirectResponse(f"/secretaria/avisos/{job.notice_id}/publicacao", status_code=303)


@app.get("/api/social-jobs/{job_id}/image")
def get_social_image(
    job_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    user = require_user(request, db)
    job = require_secretary_social_job(job_id, user, db)
    asset = db.scalar(select(SocialImage).where(SocialImage.job_id == job.id))
    if asset is None:
        raise HTTPException(status_code=404, detail="Imagem n\u00e3o encontrada.")
    path = SOCIAL_IMAGE_DIR / asset.filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Arquivo de imagem n\u00e3o encontrado.")
    return FileResponse(path, media_type=asset.content_type)


