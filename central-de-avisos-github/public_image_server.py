"""Servidor mínimo para o túnel HTTPS do Instagram; não expõe a aplicação web."""

from io import BytesIO
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from PIL import Image
from sqlalchemy import select

from app.database import SessionLocal
from app.models import SocialImage

IMAGE_DIR = Path(__file__).resolve().parent / "uploads" / "social"
app = FastAPI(title="Publicação de imagens sociais")


@app.get("/public/social-images/{filename}")
def public_social_image(filename: str):
    # Somente arquivos já vinculados a um rascunho podem ser servidos ao Meta.
    if Path(filename).name != filename:
        raise HTTPException(status_code=404, detail="Imagem não encontrada.")
    with SessionLocal() as db:
        asset = db.scalar(select(SocialImage).where(SocialImage.filename == filename))
        if asset is None or asset.content_type not in {"image/jpeg", "image/png", "image/webp"}:
            raise HTTPException(status_code=404, detail="Imagem não encontrada.")
        path = IMAGE_DIR / filename
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Arquivo não encontrado.")
        try:
            with Image.open(path) as source:
                output = BytesIO()
                source.convert("RGB").save(output, format="JPEG", quality=90, optimize=True)
        except Exception as exc:
            raise HTTPException(status_code=422, detail="Não foi possível preparar a imagem.") from exc
    return Response(output.getvalue(), media_type="image/jpeg", headers={"Cache-Control": "public, max-age=300"})
