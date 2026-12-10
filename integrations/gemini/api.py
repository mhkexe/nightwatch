import asyncio
import logging
import os
import secrets
from typing import Annotated

from fastapi import APIRouter, FastAPI, Header, HTTPException, Request
from google import genai
from google.auth.exceptions import DefaultCredentialsError, RefreshError
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel, Field, field_validator

logger = logging.getLogger(__name__)

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_GEMINI_FALLBACK_MODEL = "gemini-3.1-flash-lite"
DEFAULT_CLOUD_LOCATION = "global"
GEMINI_TIMEOUT_SECONDS = 20

router = APIRouter()


class GenerateRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=12_000)

    @field_validator("prompt")
    @classmethod
    def prompt_must_not_be_blank(cls, prompt: str) -> str:
        prompt = prompt.strip()
        if not prompt:
            raise ValueError("prompt must not be blank")
        return prompt


class GenerateResponse(BaseModel):
    model: str
    text: str


def _generation_config() -> types.GenerateContentConfig:
    return types.GenerateContentConfig(
        temperature=0.1,
        max_output_tokens=1024,
    )


@router.get("/gemini/")
async def gemini_endpoint_info():
    return {
        "method": "POST",
        "path": "/gemini/",
        "authentication": "Bearer token required",
        "request_example": {"prompt": "Return exactly OK."},
    }


async def start_gemini(app: FastAPI) -> None:
    project = os.getenv("GOOGLE_CLOUD_PROJECT", "").strip()
    location = os.getenv("GOOGLE_CLOUD_LOCATION", DEFAULT_CLOUD_LOCATION).strip()
    endpoint_token = os.getenv("GEMINI_ENDPOINT_TOKEN", "").strip()
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    model = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip()
    fallback_model = os.getenv(
        "GEMINI_FALLBACK_MODEL", DEFAULT_GEMINI_FALLBACK_MODEL
    ).strip()
    if model != DEFAULT_GEMINI_MODEL:
        raise ValueError(f"GEMINI_MODEL must be {DEFAULT_GEMINI_MODEL}")
    if fallback_model != DEFAULT_GEMINI_FALLBACK_MODEL:
        raise ValueError(
            f"GEMINI_FALLBACK_MODEL must be {DEFAULT_GEMINI_FALLBACK_MODEL}"
        )

    app.state.gemini_endpoint_token = endpoint_token
    app.state.gemini_model = model
    app.state.gemini_fallback_model = fallback_model
    app.state.gemini_client = None

    if not location:
        location = DEFAULT_CLOUD_LOCATION
    if api_key:
        app.state.gemini_client = genai.Client(api_key=api_key).aio
    elif project:
        app.state.gemini_client = genai.Client(
            enterprise=True,
            project=project,
            location=location,
            http_options=types.HttpOptions(
                api_version="v1",
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        ).aio


async def stop_gemini(app: FastAPI) -> None:
    client = app.state.gemini_client
    if client is not None:
        await client.aclose()


@router.post("/gemini/", response_model=GenerateResponse)
@router.post("/gemini/generate", response_model=GenerateResponse)
async def generate_with_gemini(
    payload: GenerateRequest,
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> GenerateResponse:
    endpoint_token = request.app.state.gemini_endpoint_token
    if not endpoint_token:
        raise HTTPException(status_code=503, detail="Gemini Cloud is not configured")

    scheme, separator, supplied_token = (authorization or "").partition(" ")
    if (
        scheme.lower() != "bearer"
        or not separator
        or not secrets.compare_digest(supplied_token, endpoint_token)
    ):
        raise HTTPException(
            status_code=401,
            detail="A valid bearer token is required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    client = request.app.state.gemini_client
    if client is None:
        raise HTTPException(
            status_code=503,
            detail="Set GOOGLE_CLOUD_PROJECT and GEMINI_ENDPOINT_TOKEN",
        )

    model = request.app.state.gemini_model
    fallback_model = request.app.state.gemini_fallback_model
    used_model = model
    try:
        async with asyncio.timeout(GEMINI_TIMEOUT_SECONDS):
            try:
                response = await client.models.generate_content(
                    model=model,
                    contents=payload.prompt,
                    config=_generation_config(),
                )
            except genai_errors.APIError as exc:
                if exc.code != 429:
                    raise
                logger.warning(
                    "Gemini model %s is resource exhausted; trying fallback %s",
                    model,
                    fallback_model,
                )
                response = await client.models.generate_content(
                    model=fallback_model,
                    contents=payload.prompt,
                    config=_generation_config(),
                )
                used_model = fallback_model
    except TimeoutError as exc:
        logger.warning("Gemini Cloud request timed out")
        raise HTTPException(status_code=504, detail="Gemini request timed out") from exc
    except (DefaultCredentialsError, RefreshError) as exc:
        logger.warning("Google Cloud credentials are unavailable")
        raise HTTPException(
            status_code=503,
            detail="Google Cloud credentials are unavailable",
        ) from exc
    except genai_errors.APIError as exc:
        logger.warning(
            "Gemini Cloud API request failed with status %s: %s",
            exc.code,
            exc.message,
        )
        if exc.code == 429:
            status_code = 503
            detail = "Gemini Cloud is rate limited"
        elif exc.code in {401, 403}:
            status_code = 503
            detail = "Google Cloud credentials or IAM permissions are insufficient"
        else:
            status_code = 502
            detail = "Gemini Cloud API request failed"
        raise HTTPException(
            status_code=status_code,
            detail=detail,
        ) from exc

    text = response.text
    if not text or not text.strip():
        raise HTTPException(status_code=502, detail="Gemini returned no text")

    return GenerateResponse(model=used_model, text=text.strip())
