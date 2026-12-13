"""Usage (/api/usage) and the user's memories (/api/memories)."""

from __future__ import annotations

import asyncio
import json

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import JSONResponse

from simp_agent.memory_store import MdMemoryStore, delete_user_memory

from .. import budget
from ..models import MemoryEdit, MemoryPatch, mem_slug


def mount(app: FastAPI, settings: dict, mgr, store, user) -> None:
    @app.get("/api/usage")
    async def usage(u=Depends(user)):
        billing = budget.billing(settings)  # read per call: billing.points_per_usd is a runtime setting
        c = await store.credits(u["id"], billing[1]) if billing[0] else {}
        return {"today_usd": round(await store.spent(u["id"], budget.day_start()), 4),
                "paused": mgr.paused(),
                "billing_enabled": billing[0], "points_balance": c.get("balance"), "points_granted": c.get("granted")}

    async def mem_store(u, agent: str | None) -> MdMemoryStore:
        """The user's memory for ?agent= (default agent if absent); an agent that is not theirs is a 404."""
        mine = set(await store.agent_ids(u["id"]))
        if agent and agent not in mine:
            raise HTTPException(404, "no such agent")
        return MdMemoryStore(mgr.mem_root, u["id"], agent or await store.default_agent(u["id"]), mgr.mem_log, mgr.redact.mask)

    def mem_json(f: dict) -> dict:
        return {k: f[k] for k in ("name", "description", "level", "updated", "content", "provenance")}

    @app.get("/api/memories")
    async def list_memories(agent: str | None = None, u=Depends(user)):
        return [mem_json(f) for f in await asyncio.to_thread((await mem_store(u, agent)).list)]

    @app.get("/api/memories/export")
    async def export_memories(agent: str | None = None, u=Depends(user)):
        return JSONResponse([mem_json(f) for f in await asyncio.to_thread((await mem_store(u, agent)).list)],
                            headers={"content-disposition": 'attachment; filename="memories.json"'})

    @app.post("/api/memories")
    async def add_memory(m: MemoryEdit, agent: str | None = None, u=Depends(user)):
        if not m.content.strip():
            raise HTTPException(400, "content is empty")
        content = m.content.strip()
        desc = m.description if m.description is not None else content.splitlines()[0][:200]
        ms = await mem_store(u, agent)
        if m.name is not None:
            names = [m.name]
        else:  # auto name: skip names in use, so a new note never replaces an old one
            base, taken = mem_slug(desc or content), {f["name"] for f in await asyncio.to_thread(ms.list)}
            names = [n for n in (base if i < 2 else f"{base[:56]}-{i}" for i in range(1, 100)) if n not in taken][:5]
        for i, name in enumerate(names):
            try:
                return {"result": await asyncio.to_thread(ms.write, name, content, desc, m.level, "user"), "name": name}
            except ValueError as e:  # e.g. a reserved name: an auto name tries the next one
                if i == len(names) - 1:
                    raise HTTPException(400, str(e))

    @app.patch("/api/memories/{name}")
    async def edit_memory(name: str, m: MemoryPatch, agent: str | None = None, u=Depends(user)):
        new = m.model_dump()
        if not await asyncio.to_thread(lambda ms: ms.patch(name, **new), await mem_store(u, agent)):
            raise HTTPException(404, "no such memory")
        return {"ok": True}

    @app.delete("/api/memories/{name}")
    async def delete_memory(name: str, agent: str | None = None, u=Depends(user)):
        if not await asyncio.to_thread((await mem_store(u, agent)).delete, name, "user"):
            raise HTTPException(404, "no such memory")
        return {"ok": True}

    @app.delete("/api/memories")
    async def delete_all_memories(u=Depends(user)):
        await asyncio.to_thread(delete_user_memory, mgr.mem_root, mgr.mem_log, u["id"])
        for aid in await store.agent_ids(u["id"]):
            # "already read" up to now: without it dreamy would read every old chat again and rebuild what was deleted
            seen = await store.last_seqs(u["id"], aid)
            await asyncio.to_thread(mgr.mem_log.add, u["id"], aid, "dream", None, "dreamy", query=json.dumps(
                {"note": "memory deleted by user; learn only from new chats", "seen": seen}))
        return {"ok": True}
