import json
import logging
import re
from pathlib import Path

from google import genai
from google.genai import types
from google.genai.errors import ServerError

from app.config import GEMINI_API_KEY, GEMINI_FALLBACK_MODEL, GEMINI_MODEL

logger = logging.getLogger(__name__)
PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "gerar_mensagem_unica_v2.txt"


class GeminiNotConfigured(Exception):
    pass


class InvalidGeminiResponse(Exception):
    pass


def _read_message(response) -> str:
    parsed = getattr(response, "parsed", None)
    if isinstance(parsed, dict):
        message = parsed.get("mensagem")
        if isinstance(message, str) and message.strip():
            return message.strip()

    try:
        data = json.loads(response.text or "{}")
    except json.JSONDecodeError as exc:
        candidates = getattr(response, "candidates", None) or []
        finish_reason = getattr(candidates[0], "finish_reason", "unknown") if candidates else "unknown"
        raise InvalidGeminiResponse(
            f"Gemini retornou JSON incompleto ou inválido (motivo de encerramento: {finish_reason})."
        ) from exc

    message = data.get("mensagem") if isinstance(data, dict) else None
    if not isinstance(message, str) or not message.strip():
        raise InvalidGeminiResponse("Gemini não retornou o campo 'mensagem' preenchido.")
    return message.strip()


def generate_publication_message(title: str, body: str) -> str:
    if not GEMINI_API_KEY:
        raise GeminiNotConfigured

    client = genai.Client(api_key=GEMINI_API_KEY)
    schema = {
        "type": "OBJECT",
        "properties": {
            "mensagem": {"type": "STRING"},
        },
        "required": ["mensagem"],
    }
    prompt_template = PROMPT_PATH.read_text(encoding="utf-8")
    values = {"titulo": title, "conteudo": body}
    contents = re.sub(
        r"{{(titulo|conteudo)}}",
        lambda match: values[match.group(1)],
        prompt_template,
    )
    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=schema,
        temperature=0.4,
        max_output_tokens=2048,
    )
    try:
        used_fallback = False
        response = client.models.generate_content(
            model=GEMINI_MODEL, contents=contents, config=config
        )
    except ServerError as exc:
        if exc.code != 503 or GEMINI_FALLBACK_MODEL == GEMINI_MODEL:
            raise
        logger.warning(
            "Gemini retornou 503 no modelo %s; tentando modelo alternativo %s.",
            GEMINI_MODEL,
            GEMINI_FALLBACK_MODEL,
        )
        used_fallback = True
        response = client.models.generate_content(
            model=GEMINI_FALLBACK_MODEL, contents=contents, config=config
        )

    try:
        return _read_message(response)
    except InvalidGeminiResponse:
        if used_fallback or GEMINI_FALLBACK_MODEL == GEMINI_MODEL:
            raise
        logger.warning(
            "Gemini retornou uma resposta estruturada inválida no modelo %s; tentando %s.",
            GEMINI_MODEL,
            GEMINI_FALLBACK_MODEL,
        )
        fallback_response = client.models.generate_content(
            model=GEMINI_FALLBACK_MODEL, contents=contents, config=config
        )
        return _read_message(fallback_response)
