#!/usr/bin/env python3
"""Sandalphon Gateway — FastAPI proxy with automatic OpenAI → DeepSeek fallback.

Features:
- Transparent POST /v1/chat/completions proxy
- Automatic fallback on 429 / 5xx from primary provider
- Model remapping on fallback (e.g., gpt-4o → deepseek-chat)
- Streaming support (SSE passthrough)
- Health-check endpoint
"""

from __future__ import annotations

import json
import os
from typing import AsyncGenerator

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

# ---------------------------------------------------------------------------
# Bootstrap
# ---------------------------------------------------------------------------
load_dotenv()

PRIMARY_URL: str = os.environ.get(
    "PRIMARY_URL", "https://api.openai.com/v1/chat/completions"
)
PRIMARY_KEY: str = os.environ.get("PRIMARY_KEY", "")
BACKUP_URL: str = os.environ.get(
    "BACKUP_URL", "https://api.deepseek.com/v1/chat/completions"
)
BACKUP_KEY: str = os.environ.get("BACKUP_KEY", "")
BACKUP_MODEL: str = os.environ.get("BACKUP_MODEL", "deepseek-chat")

# HTTP status codes that trigger automatic fallback
FALLBACK_STATUSES: frozenset[int] = frozenset({429, 500, 502, 503})

# ---------------------------------------------------------------------------
# Startup validation
# ---------------------------------------------------------------------------
if not PRIMARY_KEY and not BACKUP_KEY:
    print("⚠️  WARNING: Both PRIMARY_KEY and BACKUP_KEY are empty. The proxy will always return 502.", flush=True)
elif not PRIMARY_KEY:
    print("⚠️  WARNING: PRIMARY_KEY is empty. The proxy will always fallback to backup.", flush=True)
elif not BACKUP_KEY:
    print("⚠️  WARNING: BACKUP_KEY is empty. The fallback will not work.", flush=True)

# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------
app = FastAPI(title="Sandalphon Gateway — OpenAI / DeepSeek Proxy")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _content_type(response: httpx.Response) -> str:
    """Extract only the Content-Type header (httpx already handles encoding)."""
    return response.headers.get("content-type", "application/json")


async def _stream_chunks(response: httpx.Response) -> AsyncGenerator[bytes, None]:
    """Async-generator that yields raw bytes from a streaming response.

    The ``finally`` block guarantees the underlying connection is closed
    even if the upstream client disconnects early.
    """
    try:
        async for chunk in response.aiter_bytes():
            yield chunk
    finally:
        await response.aclose()


async def _send_request(
    client: httpx.AsyncClient,
    url: str,
    api_key: str,
    content: bytes,
    *,
    stream: bool = False,
) -> httpx.Response:
    """Dispatch a POST request to *url* with JSON *content*.

    When ``stream=True`` the response body is **not** pre-read — the caller
    is responsible for consuming and closing the response.
    """
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    if stream:
        req = client.build_request("POST", url, content=content, headers=headers)
        return await client.send(req, stream=True)

    return await client.post(url, content=content, headers=headers)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
@app.get("/health")
async def health() -> dict[str, str]:
    """Liveness probe — shows which providers are configured."""
    return {"status": "ok", "primary": PRIMARY_URL, "backup": BACKUP_URL}


@app.post("/v1/chat/completions")
async def chat_proxy(request: Request) -> Response:
    """Proxy a chat-completion request with automatic fallback."""

    # --- Parse incoming request ------------------------------------------------
    body_bytes: bytes = await request.body()
    body_json: dict[str, object] = json.loads(body_bytes)
    is_stream: bool = bool(body_json.get("stream", False))

    async with httpx.AsyncClient(timeout=120.0) as client:
        # ── Primary provider ──────────────────────────────────────────────
        print("🤖 Primary → OpenAI")
        primary_resp: httpx.Response | None = None
        primary_status: str | int = "unreachable"
        try:
            primary_resp = await _send_request(
                client, PRIMARY_URL, PRIMARY_KEY, body_bytes, stream=is_stream
            )
        except (httpx.RequestError, httpx.TimeoutException) as exc:
            print(f"⚠️  Primary unreachable ({exc}) → activating fallback")
            # Falls through to the fallback block below.

        # Primary success — return directly
        if (
            primary_resp is not None
            and primary_resp.status_code not in FALLBACK_STATUSES
            and primary_resp.status_code < 400
        ):
            if is_stream:
                return StreamingResponse(
                    _stream_chunks(primary_resp),
                    media_type="text/event-stream",
                    headers={"Content-Type": "text/event-stream"},
                )
            return Response(
                content=primary_resp.content,
                status_code=primary_resp.status_code,
                headers={"Content-Type": _content_type(primary_resp)},
            )

        # ── Fallback ─────────────────────────────────────────────────────
        if primary_resp is not None:
            primary_status = primary_resp.status_code
            print(f"⚠️  Primary HTTP {primary_status} → activating fallback")
            # Consume & close primary response so the connection is released
            await primary_resp.aclose()

        # --- Remap model name for backup provider -------------------------
        original_model = body_json.get("model", "?")
        body_json["model"] = BACKUP_MODEL
        print(f"📝  Model remap: '{original_model}' → '{BACKUP_MODEL}'")
        fallback_bytes = json.dumps(body_json).encode()

        # --- Send to backup -----------------------------------------------
        print("🚀 Fallback → DeepSeek")
        try:
            backup_resp = await _send_request(
                client, BACKUP_URL, BACKUP_KEY, fallback_bytes, stream=is_stream
            )
        except (httpx.RequestError, httpx.TimeoutException) as exc:
            # Network-level or timeout failure reaching backup
            return JSONResponse(
                {"error": "Both providers unreachable.", "backup_error": str(exc)},
                status_code=502,
            )

        # --- Backup returned an error status ------------------------------
        if backup_resp.status_code >= 400:
            try:
                detail = await backup_resp.aread()
            except Exception:
                detail = b""
            await backup_resp.aclose()

            return JSONResponse(
                {
                    "error": "Both providers failed.",
                    "primary_status": primary_status,
                    "backup_status": backup_resp.status_code,
                    "backup_detail": detail.decode(errors="replace")[:1000],
                },
                status_code=502,
            )

        # --- Backup success -----------------------------------------------
        if is_stream:
            return StreamingResponse(
                _stream_chunks(backup_resp),
                media_type="text/event-stream",
                headers={"Content-Type": "text/event-stream"},
            )
        return Response(
            content=backup_resp.content,
            status_code=backup_resp.status_code,
            headers={"Content-Type": _content_type(backup_resp)},
        )


# ---------------------------------------------------------------------------
# Entry-point
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=3000)
