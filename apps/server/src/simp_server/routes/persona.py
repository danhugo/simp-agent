"""The persona (/api/persona), outfits (/api/outfits) and the outfit model calls (/api/persona/*)."""

from __future__ import annotations

import dataclasses
import logging

from fastapi import Depends, FastAPI, HTTPException

from simp_agent.agent import api_key_opts
from simp_agent.ai import AssistantMessage, Context, TextContent, Tool, ToolCall, ToolResultMessage, UserMessage
from simp_agent.session.profile import build_model

from .. import budget, persona as persona_mod
from ..models import OutfitIn, PersonaAgent, PersonaGen, PersonaIn, PersonaRoute
from ..prompts import MAX_OUTFITS

log = logging.getLogger("simp_server")


def mount(app: FastAPI, settings: dict, mgr, store, user) -> None:
    @app.get("/api/persona")
    async def get_persona(u=Depends(user)):
        return await store.persona(u["id"])

    @app.put("/api/persona")
    async def put_persona(body: PersonaIn, u=Depends(user)):
        await store.set_persona(u["id"], body.model_dump() if (body.hat or body.bottom or body.face or body.instruction) else dict())
        return {"ok": True}

    @app.get("/api/outfits")
    async def list_outfits(u=Depends(user)):
        return await store.outfits(u["id"])

    @app.post("/api/outfits")
    async def add_outfit(body: OutfitIn, u=Depends(user)):
        if body.kind != "outfit":  # a piece keeps only its own slot
            for k in ("hat", "bottom", "face"):
                if k != body.kind:
                    setattr(body, k, "")
        if not (body.hat or body.bottom or body.face):
            raise HTTPException(400, f"a {body.kind} needs its code")
        if sum(o["kind"] == body.kind for o in await store.outfits(u["id"])) >= MAX_OUTFITS:
            raise HTTPException(400, f"the collection is full ({MAX_OUTFITS} {body.kind}s); delete one first")
        return {"id": await store.add_outfit(u["id"], body.name, body.description, body.hat, body.bottom, body.kind, body.face)}

    @app.delete("/api/outfits/{oid}")
    async def delete_outfit(oid: str, u=Depends(user)):
        if not await store.delete_outfit(u["id"], oid):
            raise HTTPException(404, "no such outfit")
        return {"ok": True}

    async def persona_call(profile: str, uid: str, ctx: Context, max_tokens: int):
        """one model call for the outfit tools, metered like chat; returns the final message"""
        pr = settings["profiles"].get(profile)
        if pr is None:
            raise HTTPException(400, f"unknown profile {profile!r}")
        model = build_model(pr)
        model = dataclasses.replace(model, max_tokens=max(model.max_tokens or 0, max_tokens),
                                    compat={**model.compat, "reasoning_effort": "low"})

        async def check():
            if mgr.paused():
                return "budget: server paused by the admin"
            return await budget.out_of_points(settings, store, uid)

        msg = None
        async for ev in budget.guard(mgr.stream_fn, check)(model, ctx, **await api_key_opts(mgr.api_key_for(model), model)):
            if ev["type"] in ("done", "error"):
                msg = ev["message"]
        if msg is None or msg.stop_reason == "error":
            raise HTTPException(502, (msg.error if msg else None) or "no response from the model")
        usage = {"input": msg.usage.get("input", 0), "output": msg.usage.get("output", 0)}
        await store.add_usage(uid, "persona", model.id, **usage, cost=budget.cost(pr, usage))
        log.info("persona call: %s input=%d cached=%d output=%d", ctx.system_prompt[:40].replace("\n", " "),
                 usage["input"], msg.usage.get("cached", 0), usage["output"])
        return msg

    @app.post("/api/persona/agent")
    async def persona_agent(body: PersonaAgent, u=Depends(user)):
        """one step of the outfit agent: the app runs the draw calls it returns (checks them) and calls again"""
        msgs: list = []
        for m in body.messages:
            if m.get("role") == "user":
                img = m.get("image") or ""
                ok = img.startswith("data:image/") and len(img) < 1_500_000
                msgs.append(UserMessage(str(m.get("content", ""))[:4000], images=[img] if ok else []))
            elif m.get("role") == "assistant":
                parts: list = [TextContent(str(m["content"]))] if m.get("content") else []
                parts += [ToolCall(str(c.get("id")), "draw", {"slot": c.get("slot"), "code": c.get("code", "")}) for c in m.get("calls") or []]
                msgs.append(AssistantMessage(content=parts, stop_reason="tool_use" if m.get("calls") else "stop"))
            elif m.get("role") == "tool":
                msgs.append(ToolResultMessage(str(m.get("id")), "draw", str(m.get("content", ""))[:3000], bool(m.get("error"))))
        tool = Tool(persona_mod.DRAW_TOOL["name"], persona_mod.DRAW_TOOL["description"], persona_mod.DRAW_TOOL["parameters"])
        msg = await persona_call(body.profile, u["id"], Context(persona_mod.agent_system(), msgs, [tool]), 16000)
        calls = [{"id": c.id, "slot": c.arguments.get("slot"), "code": str(c.arguments.get("code", ""))}
                 for c in msg.tool_calls() if c.arguments.get("slot") in ("hat", "bottom", "face")]
        return {"text": msg.text(), "calls": calls}

    @app.post("/api/persona/route")
    async def route_persona(body: PersonaRoute, u=Depends(user)):
        have = [x for x in body.have if x in ("hat", "bottom", "face")]
        msgs: list = []
        for t in body.turns:  # unchanged turn after turn, so a prompt cache serves them
            msgs += [UserMessage(t.get("user", "")), AssistantMessage(content=[TextContent(t.get("reply", ""))])]
        msgs.append(UserMessage(persona_mod.route_message(body.message, have)))
        ctx = Context(persona_mod.ROUTE_SYSTEM, msgs, [])
        msg = await persona_call(body.profile, u["id"], ctx, 2000)
        return persona_mod.parse_route(msg.text(), have)

    @app.post("/api/persona/generate")
    async def generate_persona(body: PersonaGen, u=Depends(user)):
        if body.history and body.edit:  # a change in the outfit chat: earlier turns as a real conversation
            h0 = body.history[0]  # the first turn exactly as the piece was first drawn (prompt cache, and its description)
            first = persona_mod.user_message(h0.get("desc") or body.description, h0.get("other", body.other))
            msgs = [UserMessage(t) if role == "user" else AssistantMessage(content=[TextContent(t)])
                    for role, t in persona_mod.turns(body.history, first, body.edit, body.code, body.error, body.other)]
            if body.image:  # a picture sent with this change goes with the newest turn
                msgs[-1] = UserMessage(msgs[-1].content, images=[body.image])
            ctx = Context(persona_mod.system(body.slot), msgs, [])
        else:
            ctx = Context(persona_mod.system(body.slot), [UserMessage(persona_mod.user_message(
                body.description, body.other, body.code, body.error, bool(body.image), body.edit), images=[body.image] if body.image else [])], [])
        problem = ""
        for _ in range(2):  # one retry when the answer has no code (cut off, or prose instead of code)
            msg = await persona_call(body.profile, u["id"], ctx, 12000)
            try:
                return {"code": persona_mod.parse(msg.text())}
            except ValueError as e:
                problem = f"{e} (stop_reason={msg.stop_reason})"
                log.warning("persona: %s", problem)
        raise HTTPException(502, problem)
