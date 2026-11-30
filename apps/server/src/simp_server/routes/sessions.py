"""Sessions: list, new, delete, commands, and the event stream (SSE)."""

from __future__ import annotations

import asyncio

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import ValidationError

from simp_agent.coding import clean_locale, clean_location

from .. import protocol as p
from ..fake import sse
from ..prompts import HEARTBEAT


def mount(app: FastAPI, settings: dict, mgr, store, user, authed) -> None:
    @app.get("/api/sessions")
    async def list_sessions(u=Depends(user)) -> list[p.SessionInfo]:
        return [mgr.info(r) for r in await store.list_sessions(u["id"])]

    @app.post("/api/sessions")
    async def new_session(request: Request, u=Depends(user)) -> p.SessionInfo:
        body = await request.json() if await request.body() else dict()
        profile = body.get("profile") or settings["default_profile"]
        if profile not in settings["profiles"]:
            raise HTTPException(400, f"unknown profile {profile!r}; have {sorted(settings['profiles'])}")
        locale, timezone = clean_locale(body.get("locale"), body.get("timezone"))
        return mgr.info(await store.add_session(u["id"], profile, body.get("title", ""), locale, timezone,
                                                 clean_location(body.get("location"))))


    @app.delete("/api/sessions/{sid}")
    async def delete_session(sid: str, u=Depends(user)):
        if (row := await store.get_session(u["id"], sid)) is None:
            raise HTTPException(404, "no such session")
        await mgr.drop(sid, row["sandbox_ref"])
        await store.delete_session(u["id"], sid)
        return {"ok": True}

    @app.post("/api/sessions/{sid}/commands")
    async def post_command(sid: str, request: Request, u=Depends(user)):
        try:
            c = p.command.validate_python(await request.json())
        except ValidationError as e:
            raise HTTPException(422, e.errors(include_url=False)) from None
        await (await mgr.get(u, sid)).command(c)
        return {"ok": True}

    @app.get("/api/sessions/{sid}/events")
    async def events(sid: str, request: Request, after: int | None = None, tail: int = 0, u=Depends(user)):
        run = await mgr.get(u, sid)
        first, q = run.subscribe(after if after is not None else int(request.headers.get("last-event-id") or 0),
                                 max(0, min(tail, 1000)))

        async def gen():
            try:
                for ev in first:
                    yield sse(ev)
                while q in run.subs or not q.empty():  # dropped (queue overflow): send what we have, then end
                    try:
                        yield sse(await asyncio.wait_for(q.get(), HEARTBEAT))
                    except TimeoutError:
                        if await request.is_disconnected() or await authed(request) is None:
                            return  # gone, or its token was revoked/rotated
                        yield ": ping\n\n"
            finally:
                run.subs.discard(q)

        return StreamingResponse(gen(), media_type="text/event-stream")

    @app.get("/api/sessions/{sid}/history")
    async def history(sid: str, before: int, turns: int = 10, u=Depends(user)):
        """An older page of a chat (the event stream sent only its last turns): its durable events, oldest first."""
        events, first = (await mgr.get(u, sid)).history(before, max(1, min(turns, 100)))
        return {"events": events, "first_seq": first}
