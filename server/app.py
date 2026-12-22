"""Tidy Organizer over the web: /mcp for the assistants, /review for the
person. Run locally with: uvicorn server.app:app"""
from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.responses import (
    HTMLResponse, JSONResponse, PlainTextResponse, Response)
from starlette.routing import Route

from . import mcp
from .service import Problem, Service
from .store import StoreError, from_env

HERE = Path(__file__).resolve().parent
MAX_BODY = 200_000
_PAGE_HEADERS = {
    "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff", "X-Robots-Tag": "noindex",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; "
        "script-src 'unsafe-inline'; connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"),
}


def _host() -> str:
    # Vercel sets this to the project's own address. A request's Host
    # header is not trusted for links a person will open.
    return os.environ.get("TIDY_BASE_URL") or (
        "https://" + os.environ["VERCEL_PROJECT_PRODUCTION_URL"]
        if os.environ.get("VERCEL_PROJECT_PRODUCTION_URL")
        else "http://localhost:8000")


async def _json(request):
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY:
            raise ValueError("too large")
    return json.loads(body)


def create_app(store=None, base_url: str | None = None) -> Starlette:
    service = Service(store or from_env(), base_url or _host())
    page = (HERE / "review.html").read_text(encoding="utf-8")
    pages = {f"/{name}": (HERE / f"{name or 'home'}.html").read_text(
        encoding="utf-8") for name in ("", "privacy", "terms", "support")}

    async def mcp_route(request):
        try:
            message = await _json(request)
        except ValueError:
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {
                "code": -32700, "message": "Parse error"}}, 400)
        reply = await run_in_threadpool(mcp.handle, service, message)
        return Response(status_code=202) if reply is None \
            else JSONResponse(reply)

    async def review(request):
        return HTMLResponse(page, headers=_PAGE_HEADERS)

    async def state(request):
        return await _answer(service.get_status, request.path_params["ws"])

    async def approve(request):
        # Only this site's own page may post here, from a real click.
        origin = request.headers.get("origin", "")
        kind = request.headers.get("content-type", "").split(";")[0]
        if (urlsplit(origin).netloc != urlsplit(service.base_url).netloc
                or kind != "application/json"):
            return JSONResponse({"error": "Open the review page to "
                                          "approve."}, 403)
        try:
            body = await _json(request)
        except ValueError:
            return JSONResponse({"error": "Bad request."}, 400)
        items = body.get("items") if isinstance(body, dict) else None
        return await _answer(service.approve, request.path_params["ws"], items)

    async def _answer(fn, *args):
        try:
            return JSONResponse(await run_in_threadpool(fn, *args),
                                headers={"Cache-Control": "no-store"})
        except Problem as exc:
            return JSONResponse({"error": str(exc)}, 409)
        except StoreError:
            return JSONResponse({"error": "Saving is not working right now. "
                                          "Try again in a minute."}, 503)

    async def health(request):
        return JSONResponse({"ok": True, "version": mcp.VERSION})

    async def front(request):
        return HTMLResponse(pages[request.url.path], headers=_PAGE_HEADERS)

    async def openai_challenge(request):
        # OpenAI checks this to prove who owns the address.
        token = os.environ.get("TIDY_OPENAI_CHALLENGE")
        return PlainTextResponse(token) if token else Response(status_code=404)

    return Starlette(routes=[
        *(Route(path, front) for path in pages), Route("/healthz", health),
        Route("/.well-known/openai-apps-challenge", openai_challenge),
        Route("/mcp", mcp_route, methods=["POST"]),
        Route("/review/{ws}", review), Route("/review/{ws}/state", state),
        Route("/review/{ws}/approve", approve, methods=["POST"]),
    ])


app = create_app()
