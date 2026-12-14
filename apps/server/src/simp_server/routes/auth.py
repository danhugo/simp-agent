"""Health, Google sign-in, /api/me, the signed picture proxy, hello, profiles and models."""

from __future__ import annotations

import asyncio
import hmac
import html
import logging
import re
import shutil
from urllib.parse import quote

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field

from .. import admin
from .. import protocol as p
from .. import web_tools
from ..connections import STATE_TTL
from ..preview import image_sig, shrink_picture
from ..prompts import OAUTH_COOKIE

EMAIL = re.compile(r"[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,}")


class WaitlistIn(BaseModel):
    email: str = Field(max_length=254)
    note: str = Field("", max_length=500)

log = logging.getLogger("simp_server")


class DeleteAccountIn(BaseModel):
    confirm: str = Field(max_length=320)  # the account email, typed by hand


def mount(app: FastAPI, settings: dict, mgr, store, user, ready, check_sandbox) -> None:
    @app.get("/api/healthz")  # no auth: process alive, no external calls
    async def healthz():
        return {"ok": True}

    @app.get("/api/readyz")  # no auth: dependencies, cached ~30 s
    async def readyz():
        ok, result = await ready()
        return JSONResponse(result, status_code=200 if ok else 503)

    @app.get("/api/auth/google/start")  # no auth: the login page links here; Google is the only web sign-in
    async def google_start():
        try:
            url, nonce = mgr.conns.login_start()
        except RuntimeError as e:
            raise HTTPException(503, str(e)) from None
        r = RedirectResponse(url, 302)
        r.set_cookie(OAUTH_COOKIE, nonce, max_age=STATE_TTL, httponly=True, samesite="lax", path="/api/auth/google",
                     secure=settings.get("public_url", "").startswith("https"))
        return r

    @app.get("/api/auth/google/callback")
    async def google_callback(request: Request, state: str = "", code: str = "", error: str = ""):
        try:
            if error or not code:
                raise ValueError(error or "no code")
            email = await mgr.conns.login_callback(code, state, request.cookies.get(OAUTH_COOKIE, ""))
        except PermissionError as e:
            return HTMLResponse(html.escape(str(e)), status_code=403)
        except (ValueError, RuntimeError, httpx.HTTPError) as e:
            log.warning("google sign-in failed: %s", type(e).__name__ if isinstance(e, httpx.HTTPError) else e)
            return HTMLResponse("Google sign-in failed. Please try again.", status_code=400)
        email = email.lower()
        invited = email in {e.lower() for e in settings.get("allowed_emails", [])}
        su, known = admin.signup(settings), await store.name_taken(email)
        new_open = not invited and not known and su["open"] and await store.count_users() < su["max_users"]
        if not invited and not new_open and not (known and su["open"]):
            # no invite and sign-up closed or full: back to the app, which shows the waitlist form
            r = RedirectResponse(f"{settings.get('web_url', 'http://localhost:5173/')}#waitlist", 302)
            r.set_cookie("simp_waitlist", quote(email.lower()), max_age=300, samesite="lax", path="/",  # prefills the form
                         secure=settings.get("public_url", "").startswith("https"))
            return r
        if not await store.name_taken(email.lower()) and (err := check_sandbox(settings, await store.count_users() + 1)):
            return HTMLResponse(html.escape(err), status_code=409)
        if (token := await store.google_login(email.lower())) is None:
            return HTMLResponse("This account is revoked. Ask the admin.", status_code=403)
        if new_open:  # first sign-in through open sign-up: starter points and storage
            uid = next(u["id"] for u in await store.list_users() if u["name"] == email)
            if su["points"]:
                await store.add_credit(uid, int(su["points"]), "welcome")
            await store.ws_set_quota(uid, float(su["quota_mb"]))
            log.info("open sign-up: new user %s", uid)
        r = RedirectResponse(f"{settings.get('web_url', 'http://localhost:5173/')}#login={token}", 302)
        r.delete_cookie(OAUTH_COOKIE, path="/api/auth/google")
        return r

    @app.get("/api/signup")  # no auth: the welcome page shows sign-in or the waitlist
    async def signup_state():
        su = admin.signup(settings)
        full = bool(su["open"]) and await store.count_users() >= su["max_users"]
        return {"open": bool(su["open"]) and not full, "full": full, "max_users": int(su["max_users"])}

    @app.post("/api/waitlist")  # no auth: anyone without an invite can ask for one
    async def waitlist(body: WaitlistIn):
        if not EMAIL.fullmatch(body.email.strip()):
            raise HTTPException(422, "Enter a valid email.")
        if not await store.join_waitlist(body.email.strip(), body.note.strip()):
            raise HTTPException(503, "The waitlist is full for now.")
        return {"ok": True}

    @app.post("/api/logout")
    async def logout(request: Request, u=Depends(user)):
        await store.logout(request.headers["authorization"][7:])
        return {"ok": True}

    @app.post("/api/account/delete")
    async def delete_account(body: DeleteAccountIn, u=Depends(user)):
        """Delete the account and everything of it: sessions and their sandboxes, connected apps (revoked),
        workspace files, memory, and every row. The typed email must match, so no stray click or bot does it."""
        if body.confirm.strip().lower() != (u["name"] or "").strip().lower():
            raise HTTPException(422, "Type your email exactly to confirm.")
        uid = u["id"]
        for s in await store.list_sessions(uid):
            try:
                await mgr.drop(s["id"], s["sandbox_ref"])
            except Exception as e:
                log.warning("delete account: drop %s failed: %s", s["id"], type(e).__name__)
        for c in await mgr.conns.list(uid):
            try:
                await mgr.conns.delete(uid, c["link_id"])  # revokes at the provider (Google, Composio, ...)
            except Exception as e:
                log.warning("delete account: revoke failed: %s", type(e).__name__)
        if mgr.uskills is not None:
            await mgr.uskills.store.wipe(uid)
            mgr.uskills.catalogs.pop(uid, None)
        mgr.tools_seen.pop(uid, None)
        await asyncio.to_thread(shutil.rmtree, mgr.mem_root / uid, True)
        await asyncio.to_thread(mgr.mem_log.delete_user, uid)
        await store.delete_user(uid)
        log.info("account deleted: %s", uid)
        return {"ok": True}

    @app.get("/api/me")
    async def me(u=Depends(user)):
        return {"name": u["name"]}

    IMAGE_MAX = web_tools.IMAGE_MAX

    @app.get("/api/image")  # no auth (an <img> sends no token): only picture URLs this server signed (see image_link)
    async def image(u: str, s: str = "", w: int = 0):
        """A picture of an answer, fetched by the server: many sites refuse hotlinked pictures, and the viewer's
        browser never contacts them. Nothing is kept; the browser caches it."""
        if not hmac.compare_digest(s, image_sig(mgr.image_key, u)):
            return Response(status_code=404)
        try:
            _, ctype, body = await asyncio.to_thread(web_tools.http_get, u, max_bytes=IMAGE_MAX + 1)
        except web_tools.WebError:
            return Response(status_code=502)
        if len(body) > IMAGE_MAX:  # cut off, it would show half a picture: the page tries its next one
            return Response(status_code=413)
        ctype = ctype.split(";")[0].strip().lower()
        if not ctype.startswith("image/") or ctype == "image/svg+xml":
            return Response(status_code=415)
        if 0 < w < 4000:  # a card: a small copy (a 1.5 MB original becomes tens of KB); the large view asks without w
            body, ctype = await asyncio.to_thread(shrink_picture, body, ctype, w)
        return Response(body, media_type=ctype, headers={"Cache-Control": "private, max-age=604800",
                                                         "X-Content-Type-Options": "nosniff"})

    @app.post("/api/hello")
    def hello(h: p.Hello):
        r = p.check_hello(h)
        return JSONResponse(r.model_dump(), status_code=400 if isinstance(r, p.HelloError) else 200)

    @app.get("/api/profiles")
    async def profiles(u=Depends(user)) -> list[str]:
        names = list(settings["profiles"])  # the default first: pages start on it
        return sorted(names, key=lambda n: n != settings.get("default_profile"))

    @app.get("/api/models")
    async def models(u=Depends(user)) -> dict[str, str]:  # profile name -> model id, for display
        return {name: pr.get("model", name) for name, pr in settings["profiles"].items()}
