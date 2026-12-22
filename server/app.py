"""Unmisfile over the web: /mcp for the assistants, /review for the
person. Run locally with: uvicorn server.app:app"""
from __future__ import annotations

import hmac
import json
import os
import re
import secrets
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.responses import (
    HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse,
    Response)
from starlette.routing import Route

from . import google, mcp
from .service import Problem, Service
from .store import StoreError, from_env

HERE = Path(__file__).resolve().parent
MAX_BODY = 200_000
FLOW = "um_flow"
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
    page, connect_page, sorry_page = (
        (HERE / name).read_text(encoding="utf-8")
        for name in ("review.html", "connect.html", "sorry.html"))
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
        ws = request.path_params["ws"]
        return await _answer(service.page_status, ws, _owner(request, ws))

    def _owner(request, ws):
        return request.cookies.get(service.cookie(ws))

    def _from_page(request):
        # Only this site's own page may post here, from a real click.
        origin = request.headers.get("origin", "")
        kind = request.headers.get("content-type", "").split(";")[0]
        return (urlsplit(origin).netloc == urlsplit(service.base_url).netloc
                and kind == "application/json")

    async def approve(request):
        if not _from_page(request):
            return JSONResponse({"error": "Open the review page to "
                                          "approve."}, 403)
        try:
            body = await _json(request)
        except ValueError:
            return JSONResponse({"error": "Bad request."}, 400)
        items = body.get("items") if isinstance(body, dict) else None
        ws = request.path_params["ws"]
        return await _answer(service.approve, ws, items, _owner(request, ws))

    async def disconnect(request):
        if not _from_page(request):
            return JSONResponse({"error": "Open the review page."}, 403)
        ws = request.path_params["ws"]
        return await _answer(service.disconnect, ws, _owner(request, ws))

    async def connect(request):
        if not google.enabled():
            return Response(status_code=404)
        return HTMLResponse(connect_page, headers=_PAGE_HEADERS)

    async def connect_go(request):
        if not google.enabled():
            return Response(status_code=404)
        # The workspace travels in a cookie, not in Google's address bar.
        nonce = secrets.token_urlsafe(24)
        reply = RedirectResponse(
            google.auth_url(service.redirect_uri, nonce), 303,
            headers={"Cache-Control": "no-store",
                     "Referrer-Policy": "no-referrer"})
        reply.set_cookie(FLOW, f"{nonce}.{request.path_params['ws']}",
                         max_age=900, path="/google", secure=True,
                         httponly=True, samesite="lax")
        return reply

    async def callback(request):
        asked, got = request.cookies.get(FLOW, ""), request.query_params
        nonce, _, ws = asked.partition(".")
        if not nonce or not hmac.compare_digest(
                nonce.encode(), got.get("state", "").encode()):
            return _sorry("This sign-in did not start here, or it took too "
                          "long. Open the link from your chat again.")
        if not got.get("code"):
            return _sorry("Google Drive was not connected. Open the link "
                          "from your chat to try again.")
        picked = [p for p in got.get("picked_file_ids", "").split(",") if p]
        try:
            owner = await run_in_threadpool(
                service.finish_connect, ws, got["code"], picked,
                _owner(request, ws))
        except Problem as exc:
            return _sorry(str(exc))
        except StoreError:
            return _sorry("Saving is not working right now. Try again in a "
                          "minute.")
        reply = RedirectResponse(f"/review/{ws}", 303, headers={
            "Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
        reply.set_cookie(service.cookie(ws), owner, max_age=7 * 86400,
                         secure=True, httponly=True, samesite="lax")
        reply.delete_cookie(FLOW, path="/google")
        return reply

    def _sorry(text):
        return HTMLResponse(sorry_page.replace("{{text}}", escape(text)),
                            400, headers=_PAGE_HEADERS)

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
        hide = "demo" if google.enabled() else "drive"
        text = re.sub(f"<!--{hide}-->.*?<!--/{hide}-->", "",
                      pages[request.url.path], flags=re.S)
        return HTMLResponse(re.sub("<!--/?(demo|drive)-->", "", text),
                            headers=_PAGE_HEADERS)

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
        Route("/review/{ws}/disconnect", disconnect, methods=["POST"]),
        Route("/connect/{ws}", connect), Route("/connect/{ws}/go", connect_go),
        Route("/google/callback", callback),
    ])


app = create_app()
