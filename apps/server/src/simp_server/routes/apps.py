"""Connections (OAuth apps -> MCP tools) and the apps portal; the API never returns tokens."""

from __future__ import annotations

import logging
import urllib.parse

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from ..connections import STATE_TTL
from ..prompts import OAUTH_COOKIE

log = logging.getLogger("simp_server")


def mount(app: FastAPI, settings: dict, mgr, store, user) -> None:
    # ---- connections (OAuth apps -> MCP tools); the API never returns tokens ----
    @app.get("/api/connections")
    async def list_connections(u=Depends(user)):
        return await mgr.conns.list(u["id"])

    @app.get("/api/apps")
    async def list_apps(u=Depends(user)):
        return await mgr.conns.list_apps(u["id"])

    @app.get("/api/apps/{app_name}")  # portal detail page
    async def app_detail(app_name: str, u=Depends(user)):
        a = next((x for x in await mgr.conns.list_apps(u["id"]) if x["app"] == app_name), None)
        if a is None:
            raise HTTPException(404, "unknown app")
        spec = mgr.conns.app_list[app_name]
        emails = {r["link_id"]: r["account_email"] for r in await store.connections(u["id"])}
        calls = [{"at": c["at"], "tool": c["tool"], "account": emails.get(c["link_id"]) or c["link_id"], "ok": bool(c["ok"]),
                  "decision": c["decision"]} for c in await store.audit(u["id"], app_name)]
        tools = mgr.tools_seen.get(u["id"], dict()).get(app_name, dict())
        return {**a, "scopes": spec.get("scopes", []), "url": spec["url"], "calls": calls,
                "tools": [{"name": n, "needs_approval": v} for n, v in sorted(tools.items())]}

    @app.post("/api/apps/{app_name}/connect")  # OAuth for this one app; body {link_id}: add its scopes to that account
    async def connect_app(app_name: str, request: Request, response: Response, u=Depends(user)):
        body = await request.json() if await request.body() else dict()
        try:
            link = None
            if body.get("link_id") and (link := await mgr.conns.link(u["id"], str(body["link_id"]))) is None:
                raise LookupError("unknown link")
            url, nonce = await mgr.conns.start(u["id"], app_name, link)
            # binds the OAuth start to this browser (cookies ignore the port: web and API share the host)
            response.set_cookie(OAUTH_COOKIE, nonce, max_age=STATE_TTL, httponly=True, samesite="lax",
                                path="/api/connections", secure=settings.get("public_url", "").startswith("https"))
            return {"url": url}
        except LookupError as e:
            raise HTTPException(404, str(e)) from None
        except RuntimeError as e:
            raise HTTPException(503, str(e)) from None

    @app.post("/api/apps/{app_name}/disconnect")  # forget one app; the last one of a provider revokes the login
    async def disconnect_app(app_name: str, u=Depends(user)):
        try:
            await mgr.conns.forget_app(u["id"], app_name)
        except LookupError as e:
            raise HTTPException(404, str(e)) from None
        mgr.portals_changed(u["id"])
        return {"ok": True}

    @app.post("/api/apps/{app_name}/{action}")
    async def toggle_app(app_name: str, action: str, u=Depends(user)):
        if action not in ("enable", "disable"):
            raise HTTPException(404, "no such action")
        try:
            await mgr.conns.set_enabled(u["id"], app_name, action == "enable")
        except LookupError as e:
            raise HTTPException(404, str(e)) from None
        except PermissionError as e:
            raise HTTPException(409, str(e)) from None
        mgr.portals_changed(u["id"])
        return {"ok": True}

    @app.get("/api/connections/{app_name}/callback")  # no bearer: the browser comes back from Google; state proves who
    async def connection_callback(request: Request, app_name: str, state: str = "", code: str = "", error: str = ""):
        web = settings.get("web_url", "http://localhost:5173/")
        try:
            nonce = request.cookies.get(OAUTH_COOKIE, "")
            if mgr.conns.is_composio(app_name):  # back from Composio's login page: no code, we ask Composio
                mgr.portals_changed(await mgr.conns.composio_callback(app_name, state, nonce))
            else:
                if error or not code:
                    raise ValueError(error or "no code")
                mgr.portals_changed(await mgr.conns.callback(app_name, code, state, nonce))
            q = {"ok": app_name}
        except (ValueError, LookupError, RuntimeError, httpx.HTTPError) as e:
            log.warning("connect %s failed: %s", app_name, type(e).__name__ if isinstance(e, httpx.HTTPError) else e)
            q = {"error": str(e)[:100] if not isinstance(e, httpx.HTTPError) else "network error"}
        r = RedirectResponse(f"{web}#crafts?{urllib.parse.urlencode(q)}", 302)
        r.delete_cookie(OAUTH_COOKIE, path="/api/connections")
        return r

    @app.post("/api/connections/{app_name}/token")
    async def save_token(app_name: str, body: dict, u=Depends(user)):
        try:
            await mgr.conns.save_token(u["id"], app_name, str(body.get("token") or ""))
        except LookupError as e:
            raise HTTPException(404, str(e)) from None
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        except httpx.HTTPError:
            raise HTTPException(502, "could not check the token (network error)") from None
        mgr.portals_changed(u["id"])
        return {"ok": True}

    @app.delete("/api/connections/{link_id}")
    async def delete_connection(link_id: str, u=Depends(user)):
        try:
            await mgr.conns.delete(u["id"], link_id)
        except LookupError as e:
            raise HTTPException(404, str(e)) from None
        mgr.portals_changed(u["id"])
        return {"ok": True}

