import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.models import RequestError, validate_request
from app.session import SessionStore


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    warm_up = asyncio.create_task(application.state.sessions.gemini_compiler.warm_up())
    yield
    warm_up.cancel()
    await application.state.sessions.aclose()


app = FastAPI(
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)
app.state.sessions = SessionStore()


def _invalid_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request) -> JSONResponse:
    try:
        body = await request.body()
        try:
            event = json.loads(body, parse_constant=_invalid_constant)
        except (ValueError, UnicodeDecodeError) as exc:
            raise RequestError("MALFORMED_JSON") from exc
        valid_event = validate_request(event)
        status, response = await request.app.state.sessions.submit(valid_event)
        return JSONResponse(status_code=status, content=response)
    except RequestError as exc:
        return JSONResponse(status_code=exc.status, content={"error": exc.code})
