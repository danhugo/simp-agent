"""One conversation (Run) and the open runs of all users (SessionManager)."""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import hashlib
import logging
import os
import re
import time
import uuid
from pathlib import Path

from fastapi import HTTPException

from simp_agent.agent import api_key_opts
from simp_agent.agent.env import ExecutionEnv
from simp_agent.ai import AssistantMessage, Context, Model, ThinkingContent, ToolResultMessage, UserMessage, from_dict, to_dict
from simp_agent.plugins import build_plugins
from simp_agent.memory_store import MdMemoryStore, MemoryLog
from simp_agent.plugins.memory import Memory
from simp_agent.plugins.office import Office
from simp_server import policy
from simp_agent.plugins.redact_secrets import RedactSecrets
from simp_agent.session import AgentSession
from simp_agent.session.profile import build_model

from . import budget, persona as persona_mod, skills as skills_mod
from . import protocol as p
from .user_skills import BUILTIN, UserSkills
from .sandboxes.toolset import DECK_DIR, OFFICE_REFERENCE_DOCX
from .connections import Connections, UserMcp, providers
from .market import INSTALL_TOOL, Market
from . import web_tools
from .thoughts import ThoughtSummarizer
from .web_tools import Web
from simp_agent.agent import MAX_REQUEST_IMAGE_BYTES
from .prompts import APP_GUIDE, DIAGRAM_HINT, EXTRACT_PROMPT, MAX_QUEUED, PREVIEW_HINT, QUEUE_MAX, TITLE_PROMPT
from .preview import UserEdits, image_link

_PATH_ARG = re.compile(r'"(?:path|file|file_path)"\s*:\s*"([^"]{1,300})"')
log = logging.getLogger("simp_server")


def core_plugins(profile: dict) -> list[str]:
    """Profile plugin names minus the always-on ones (web lives in the server, redact_secrets is added first,
    memory is always on with a per-agent MdMemoryStore; plain "memory" would share one file dir across users)."""
    return [n for n in profile.get("plugins", []) if n not in ("redact_secrets", "web", "memory")]


class SandboxSync:
    """After each tool call: the sandbox's durability hook (sync, repo mirror), if it has one. Never fails the call."""

    name = "sandbox_sync"

    def __init__(self, env):
        self.env = env

    async def tool_result(self, call, result):
        if after := getattr(self.env, "after_tool", None):
            await after()


class Run:
    """AgentSession + durable protocol log + in-flight buffers. Subscribers only get per-connection queues."""

    def __init__(self, mgr: "SessionManager", row: dict, env: ExecutionEnv, entries: list[dict]):
        self.mgr, self.sid, self.user_id, self.env, self.ref = mgr, row["id"], row["user_id"], env, row["sandbox_ref"]
        self.info = p.SessionInfo(id=row["id"], title=row["title"] or "", created=row["created"] or 0)
        self.log = [e["data"] for e in entries if e["type"] != "msg"]  # ponytail: whole log in memory
        states = [e["state"] for e in self.log if e["type"] == "run_state"]
        self.info.run_state = states[-1] if states else "idle"
        self.seq = entries[-1]["seq"] if entries else 0
        self.inflight, self.pending, self.answer = p.InFlight(), None, None
        self.subs, self.task, self.title_task = set(), None, None
        self.thoughts: ThoughtSummarizer | None = None
        self.decisions: dict[str, str] = dict()  # call_id -> approval decision, for the MCP audit log
        profiles = mgr.settings["profiles"]  # a profile removed from settings falls back to the default one
        self.profile = profiles.get(row["profile"]) or profiles[mgr.settings["default_profile"]]
        self.profile_name, self.limits = row["profile"], mgr.limits
        self.mcp = UserMcp(self)
        self.market = Market(self)
        self.model = build_model(self.profile)
        self.run_start = time.time()
        self.turns, self.stop_note = 0, "run aborted"
        no_tools = self.profile.get("tools") == []  # profile `tools = []`: no core coding tools (load tests, pure chat)
        self.has_skills = getattr(mgr.sandbox, "has_skills", False) and not no_tools  # scripts need the sandbox
        self.user_edits = UserEdits()
        self.session = AgentSession(
            self.model, tools=[] if no_tools else None, store=self, env=env, cwd=getattr(env, "root", None) or "/",
            stream_fn=self.counted_stream,
            context_file=False,  # a general agent: no AGENTS.md/CLAUDE.md (reading them woke the sandbox on every first message)
            get_api_key=mgr.api_key_for(self.model), approve=self.approve,
            messages=[from_dict(e["data"]) for e in entries if e["type"] == "msg"],
            plugins=[policy.Policy(self.verdict), *build_plugins(["redact_secrets", *core_plugins(self.profile)]), Web(mgr.keys.get("TAVILY_API_KEY"), extract=self.extract, pixabay_key=mgr.keys.get("PIXABAY_API_KEY")), Memory(store=MdMemoryStore(
                mgr.mem_root, row["user_id"], row["agent_id"], mgr.mem_log, mgr.redact.mask, session_id=row["id"])), self.mcp, self.market, SandboxSync(env), self.user_edits,
                     *([skills_mod.plugin(mgr.uskills.source(self.user_id), lambda: self.enabled_skills()), Office(OFFICE_REFERENCE_DOCX, DECK_DIR)] if self.has_skills else [])],
            plugin_config={"redact_secrets": {"secrets": list(mgr.keys.values())}},
            locale=row.get("locale"), timezone=row.get("timezone"), location=row.get("location"))
        self.session.needs_approval.add(INSTALL_TOOL)  # adding a skill or portal: always the approval card
        self.session.must_ask = lambda call: self.verdict(call)[0] == "ask"  # "always" never covers these
        self.session.agent.tool_state["look"] = self.look
        self.session.agent.steering_mode = "all"  # all queued steers reach the next turn
        self.session.add_prompt_section(  # the user's persona: style only, fenced, read fresh every turn
            "persona", lambda ctx: persona_mod.prompt_section(mgr.store.persona_sync(self.user_id)), 90)
        self.session.add_prompt_section("diagram", DIAGRAM_HINT, 21)
        self.session.add_prompt_section("app_guide", APP_GUIDE, 23)
        if (hint := getattr(mgr.sandbox, "prompt_hint", None)) and not no_tools:
            self.session.add_prompt_section("sandbox", hint + " " + PREVIEW_HINT, 5)
        self.session.subscribe(self.on_event)

    def enabled_skills(self) -> set[str]:  # read every turn: a switch on the Crafts page reaches open chats
        off = self.mgr.store.disabled_skills_sync(self.user_id)
        return {s["name"] for s in self.mgr.uskills.source(self.user_id).list() if s["name"] not in off or s["name"] in BUILTIN} if self.has_skills else set()

    async def counted_stream(self, model, ctx, **kw):
        """The agent's own LLM calls: at most limits.run_turns per run (0: no limit), then the run stops as if the user aborted."""
        self.turns += 1
        if self.limits.run_turns and self.turns > self.limits.run_turns:
            if self.state != "aborting":
                self.stop_note = f"run stopped: {self.limits.run_turns:g} turns reached"
                await self.set_state("aborting")
                self.session.abort()
            yield {"type": "error", "message": AssistantMessage(stop_reason="aborted", error=self.stop_note)}
            return
        async for ev in self.guarded_stream(model, ctx, **kw):
            yield ev

    @property
    def guarded_stream(self):
        return budget.guard(self.mgr.stream_fn, self.over_budget)

    @property
    def state(self) -> str:
        return self.info.run_state

    @property
    def busy(self) -> bool:
        return self.state in ("running", "waiting_approval", "aborting")

    # SessionStore for AgentSession: core messages share the seq counter with protocol events
    async def append(self, entry) -> None:
        self.seq += 1
        await self.mgr.store.add_entry(self.user_id, self.sid, self.seq, "msg", to_dict(entry))

    def _send(self, ev: dict) -> None:
        for q in list(self.subs):
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:  # never block the run: drop the slow client; it reconnects and gets a snapshot
                self.subs.discard(q)

    async def durable(self, cls, **kw) -> None:
        self.seq += 1
        ev = cls(seq=self.seq, **kw).model_dump()
        self.log.append(ev)
        self._send(ev)
        await self.mgr.store.add_entry(self.user_id, self.sid, ev["seq"], ev["type"], ev)

    async def recover(self) -> None:
        """A run that was busy when the process died: close it in the log so clients see a settled session."""
        if not self.busy:
            return
        log.warning("recovered interrupted run", extra={"session": self.sid})
        resolved = {e["call_id"] for e in self.log if e["type"] == "approval_resolved"}
        for e in self.log:
            if e["type"] == "approval_request" and e["call_id"] not in resolved:
                await self.durable(p.ApprovalResolved, call_id=e["call_id"], decision="aborted")
        msgs = self.session.agent.messages  # tool calls with no result yet: answer them so Continue has a valid history
        done = {m.tool_call_id for m in msgs if m.role == "tool_result"}
        last = next((m for m in reversed(msgs) if m.role == "assistant"), None)
        for c in last.tool_calls() if last else ():
            if c.id not in done:
                m = ToolResultMessage(c.id, c.name, "aborted: the server restarted before this tool finished", True)
                msgs.append(m)
                await self.append(m)
                await self.durable(p.ToolResult, call_id=c.id, tool=c.name, content=m.content, is_error=True)
        self.info.run_state = "error"  # any busy state -> error, bypassing check_transition on purpose
        await self.durable(p.RunState, state="error")
        await self.durable(p.Notice, level="warning", text="interrupted: the server restarted during this run")

    async def set_state(self, s: str) -> None:
        p.check_transition(self.state, s)
        self.info.run_state = s
        await self.durable(p.RunState, state=s, started=self.run_start if s in ("running", "waiting_approval", "aborting") else None)

    def parallel_tools(self) -> list[str]:
        """The agent's read-only tools: calls of them next to each other run at once (the chat groups them)."""
        a = getattr(self.session, "agent", None)
        tools = (a.get_tools() if getattr(a, "get_tools", None) else getattr(a, "tools", None)) or []
        return sorted(t.name for t in tools if getattr(t, "parallel", False))

    def page_start(self, before: int, turns: int) -> int:
        """The seq the page of the last `turns` user turns before `before` begins at (0 = the chat's start)."""
        starts = [e["seq"] for e in self.log if e["type"] == "user_message" and e["seq"] < before]
        return starts[-turns] if len(starts) > turns else 0

    def history(self, before: int, turns: int) -> tuple[list[dict], int]:
        """An older page of the chat: its durable events and the seq it begins at."""
        start = self.page_start(before, turns)
        return [e for e in self.log if start <= e["seq"] < before], start

    def subscribe(self, after: int, tail: int = 0) -> tuple[list[dict], asyncio.Queue]:
        """Missed durable events, then a snapshot, then live. No await here, so nothing slips in between.
        tail: a fresh client (after=0) gets only the last `tail` user turns; it asks for older ones (history)."""
        q = asyncio.Queue(QUEUE_MAX)
        self.subs.add(q)
        first = self.page_start(self.seq + 1, tail) if tail and not after else 0
        if first:
            after = first - 1
        snap = p.Snapshot(last_seq=self.seq, run_state=self.state, in_flight=self.inflight, pending_approval=self.pending,
                          title=self.info.title, run_started=self.run_start if self.busy else None, server_now=time.time(),
                          parallel_tools=self.parallel_tools(), first_seq=first)
        return [*(e for e in self.log if e["seq"] > after), snap.model_dump()], q

    async def on_event(self, e: dict) -> None:
        t, f = e["type"], self.inflight
        if t == "message_update" and e["event"]["type"] == "start":  # a new assistant message begins
            self.inflight = p.InFlight(msg_id=uuid.uuid4().hex[:8], tool_outputs=f.tool_outputs)
            self.image_tasks = dict()  # ```images line -> its picture search, started as soon as the line is written
        elif t == "message_update" and e["event"]["type"] in ("text_delta", "thinking_delta"):
            kind, delta = e["event"]["type"][:-6], e["event"]["delta"]
            off = len(getattr(f, kind))
            setattr(f, kind, getattr(f, kind) + delta)
            if kind == "text" and "\n" in delta and "```images" in f.text:
                for q in web_tools.image_queries(f.text, finished_lines=True):
                    if q not in self.image_tasks:
                        self.image_tasks[q] = web_tools.search_images(q, self.mgr.keys.get("TAVILY_API_KEY"))
            if kind == "thinking" and delta and self.mgr.settings.get("thought_summary", True):
                if self.thoughts is None:
                    self.thoughts = ThoughtSummarizer(self, self._request())
                self.thoughts.feed(f.msg_id, delta)
            elif kind == "text" and self.thoughts:
                self.thoughts.end(f.msg_id)
            cls = p.TextDelta if kind == "text" else p.ThinkingDelta
            self._send(cls(msg_id=f.msg_id, offset=off, delta=delta).model_dump())
        elif t == "message_update" and e["event"]["type"] in ("toolcall_start", "toolcall_delta") and f.msg_id:
            # the model is writing a tool call (a whole file for write): show the row now, not when it is done
            ev = e["event"]
            if ev["type"] == "toolcall_start":
                f.drafts.append(p.ToolDraft(name=ev.get("name") or ""))
                self.draft_args, self.draft_sent = "", 0
            elif f.drafts:
                self.draft_args += ev.get("delta") or ""
                d = f.drafts[-1]
                d.chars = len(self.draft_args)
                if not d.path and (m := _PATH_ARG.search(self.draft_args)):
                    d.path = m.group(1)
                elif d.chars - self.draft_sent < 1500:  # a nudge per ~1.5 KB written is enough
                    return
            else:
                return
            self.draft_sent = f.drafts[-1].chars
            self._send(p.ToolDraftUpdate(msg_id=f.msg_id, index=len(f.drafts) - 1, draft=f.drafts[-1]).model_dump())
        elif t == "tool_execution_update":
            cid, old = e["call"].id, f.tool_outputs.get(e["call"].id, "")
            f.tool_outputs[cid] = old + e["text"]
            self._send(p.ToolOutput(call_id=cid, offset=len(old), delta=e["text"]).model_dump())
        elif t == "message_end":
            await self._on_message_end(e["message"], f)
        elif t == "compaction_end":
            if e["error"]:
                await self.durable(p.Notice, level="error", text=f"compaction failed: {e['error']}")
            else:
                summary = next((m.summary for m in reversed(self.session.messages) if m.role == "compaction"), "")
                await self.durable(p.Compaction, summary=summary, tokens_before=e["tokens_before"],
                                   tokens_after=e["tokens_after"])
        elif t == "auto_retry_start":
            await self.durable(p.Notice, level="warning", text=f"retry {e['attempt']}/{e['max_attempts']}: {e['error']}")
        elif t == "auto_retry_end":
            await self.durable(p.Notice, text=f"retry {'succeeded' if e['success'] else 'failed'}")
        elif t == "plugin_error":
            await self.durable(p.Notice, level="error", text=f"plugin {e['plugin']}.{e['hook']}: {e['error']}")

    async def _on_message_end(self, m, f) -> None:
        if m.role == "user":
            if not m.meta:  # a loaded skill etc.: kept for the model, not shown in the chat
                await self.durable(p.UserMessage, text=m.content)
        elif m.role == "assistant":
            self.inflight = p.InFlight(tool_outputs=f.tool_outputs)
            if self.thoughts and f.msg_id:
                self.thoughts.end(f.msg_id)
            u = {"input": m.usage.get("input", 0), "output": m.usage.get("output", 0)}
            images = await web_tools.resolve_images(m.text(), self.mgr.keys.get("TAVILY_API_KEY"),
                                                    lambda x: image_link(self.mgr.image_key, x),
                                                    getattr(self, "image_tasks", None)) if "```images" in m.text() else {}
            await self.durable(
                p.AssistantMessage, msg_id=f.msg_id or uuid.uuid4().hex[:8], text=m.text(), usage=p.Usage(**u),
                thinking="".join(c.thinking for c in m.content if isinstance(c, ThinkingContent) and not c.redacted),
                tool_calls=[p.ToolCall(id=c.id, name=c.name, arguments=c.arguments) for c in m.tool_calls()],
                stop_reason=m.stop_reason, error=m.error, images=images)
            await self.mgr.store.add_usage(self.user_id, self.sid, self.model.id, **u, cost=budget.cost(self.profile, u))
            if not self.info.title and self.title_task is None:
                self.title_task = asyncio.create_task(self._title())
        elif m.role == "tool_result":
            f.tool_outputs.pop(m.tool_call_id, None)
            await self.durable(p.ToolResult, call_id=m.tool_call_id, tool=m.tool_name, content=m.content,
                               is_error=m.is_error)

    def verdict(self, call) -> tuple[str, str]:
        mcp_write = call.name in self.mcp.names and call.name in self.session.needs_approval
        sb = self.mgr.sandbox
        return policy.classify(call, mcp_write, getattr(sb, "toolset_line", ""),
                               net_blocked=getattr(sb, "egress", "open") == "allowlist")

    async def approve(self, call) -> str:
        """AgentSession approve callback: policy `allow` runs at once; otherwise ask every tab and wait. Abort cancels."""
        if self.verdict(call)[0] == "allow":
            return "allow"
        self.answer = asyncio.get_running_loop().create_future()
        args = self.mcp.shown_args(call) if call.name in self.mcp.names else call.arguments  # email, not link id
        if call.name == INSTALL_TOOL:  # the card shows the item's label, description and icon
            args = await self.market.card(call.arguments)
        self.pending = p.PendingApproval(call_id=call.id, tool=call.name, args=args)
        try:  # an abort can land at any await here, not only while waiting for the answer
            await self.durable(p.ApprovalRequest, call_id=call.id, tool=call.name, args=args)
            if self.state == "running":
                await self.set_state("waiting_approval")
            decision = await self.answer
        except asyncio.CancelledError:
            self.pending = None
            self._decided(call, "aborted")
            await self.durable(p.ApprovalResolved, call_id=call.id, decision="aborted")
            raise
        self.pending = None
        self._decided(call, decision)
        await self.durable(p.ApprovalResolved, call_id=call.id, decision=decision)
        if self.state == "waiting_approval":
            await self.set_state("running")
        return decision

    def _decided(self, call, decision: str) -> None:
        if call.name in self.mcp.names:  # only MCP calls are audited (and pop it), so the dict stays small
            self.decisions[call.id] = decision

    def _request(self) -> str:
        """What the user asked last (for the thought summaries): the newest user message the chat shows."""
        for m in reversed(self.session.messages):
            if m.role == "user" and not getattr(m, "meta", False) and isinstance(m.content, str):
                return m.content
        return ""

    async def on_thought(self, msg_id: str, text: str) -> None:
        await self.durable(p.ThoughtSummary, msg_id=msg_id, text=text)

    async def small_call(self, system: str, text: str, max_tokens: int = 2000, images: list = (), messages: list | None = None,
                         whole: bool = False) -> str:
        """One cheap side call (title, web_fetch extract): the title_profile model with reasoning off, else the chat
        model at low effort. Budget-guarded and recorded as usage. Raises on failure."""
        # title_profile (e.g. deepseek over openrouter): a model that can turn reasoning off, so "none".
            # Else the chat model: reasoning models think before answering, so leave room and use "low"
            # ("none" is refused by some, e.g. openai/gpt-6.1-sol: "Reasoning is mandatory"; "low" works everywhere)
        pr = self.mgr.settings["profiles"].get(self.mgr.settings.get("title_profile", ""))
        if images and pr and not build_model(pr).vision:
            pr = None  # pictures need a model that can see them
        base, effort = (build_model(pr), "none") if pr else (self.model, "low")
        if images and not base.vision:
            raise RuntimeError("no model here can view images")
        model = dataclasses.replace(base, max_tokens=max_tokens, compat={**base.compat, "reasoning_effort": effort})
        msg = None
        async for ev in self.guarded_stream(model, Context(system, messages or [UserMessage(text, images=list(images))], []),
                                            **await api_key_opts(self.mgr.api_key_for(model), model)):
            if ev["type"] in ("done", "error"):
                msg = ev["message"]
        if msg is None or msg.stop_reason == "error":
            raise RuntimeError(msg.error if msg else "no response")
        u = {"input": msg.usage.get("input", 0), "output": msg.usage.get("output", 0)}
        await self.mgr.store.add_usage(self.user_id, self.sid, model.id, **u, cost=budget.cost(pr or self.profile, u))
        log.info("small call: input=%d cached=%d output=%d", u["input"], msg.usage.get("cached", 0), u["output"],
                 extra={"session": self.sid})
        if not msg.text().strip():
            raise RuntimeError(f"empty reply (stop_reason={msg.stop_reason}, usage={u})")
        if whole and msg.stop_reason == "length":  # cut off mid-sentence: better nothing than "…bảng màu: đ"
            raise RuntimeError(f"reply cut off at max_tokens (usage={u})")
        return msg.text()

    async def extract(self, question: str, page: str) -> str:  # web_fetch(prompt=...): read the page, answer only that
        return await self.small_call(EXTRACT_PROMPT, f"<question>\n{question}\n</question>\n\n<page>\n{page}\n</page>", 4000)

    async def look(self, system: str, text: str, images: list) -> str:  # read of images: a helper looks, the chat gets text
        return await self.small_call(system, text, 1500, images=images)

    async def _title(self) -> None:
        """One extra small LLM call to name the session. Any failure leaves the title empty."""
        try:
            first = next(e["text"] for e in self.log if e["type"] == "user_message")[:2000]
            title = " ".join((await self.small_call(TITLE_PROMPT, first)).replace('"', "").replace("'", "").split())[:60]
            if not title:
                raise RuntimeError("empty title")
            self.info.title = title
            await self.mgr.store.set_title(self.user_id, self.sid, title)
            await self.durable(p.SessionTitle, title=title)
        except Exception as e:
            log.warning("session title failed: %s", e, extra={"session": self.sid})
            self.title_task = None  # the next assistant message tries again

    async def start(self, text, fresh: bool = True, images: list = (), skills: list = (), effort: str | None = None) -> None:  # text: a prompt, or a coroutine factory (continue_, compact)
        if self.has_skills:
            await self.mgr.uskills.load(self.user_id)  # the user's skills, for the prompt (cached after the first run)
        if fresh:  # a queued follow-up stays inside the same run budget
            # runtime settings (admin): a new run picks up current limits and prices; a run in progress keeps its own
            self.limits = self.mgr.limits
            self.profile = self.mgr.settings["profiles"].get(self.profile_name) or self.profile
            self.run_start = time.time()
            self.turns, self.stop_note = 0, "run aborted"
            # the user's pick (low/medium/high) for this run; a queued follow-up keeps it
            self.session.agent.model = dataclasses.replace(
                self.model, compat={**self.model.compat, "reasoning_effort": effort}) if effort else self.model
        await self.set_state("running")
        self.run_id = uuid.uuid4().hex[:8]
        log.info("run start", extra=self._ctx())
        fn = text if callable(text) else functools.partial(self.session.prompt, text, *([list(images)] if images else []),
                                                           **({"skills": list(skills)} if skills else {}))
        self.task = asyncio.create_task(self._run(fn))

    async def over_budget(self) -> str | None:
        lim, store, msg = self.limits, self.mgr.store, None
        if self.mgr.paused():
            msg = "budget: server paused by the admin"
        elif not await store.user_active(self.user_id):
            msg = "budget: user revoked"
        elif m := await budget.out_of_points(self.mgr.settings, store, self.user_id):
            msg = m
        elif await store.spent(self.user_id, self.run_start, self.sid) >= lim.run_usd:
            msg = f"budget: run limit ${lim.run_usd:g} reached"
        if msg:
            log.warning("over budget: %s", msg, extra=self._ctx())
        return msg

    def _ctx(self) -> dict:
        return {"run_id": self.run_id, "session": self.sid, "user": self.user_id}

    async def _run(self, fn) -> None:
        try:
            if self.mcp.stale or self.mcp.expired():
                await self.mcp.reload()
            await self._turn(fn)
        finally:  # never leave the session stuck busy, whatever failed (even a store write or a cancel)
            self.mgr.last_used[self.sid] = time.monotonic()
            if self.busy and self.task is asyncio.current_task():
                log.error("run stopped unexpectedly", extra=self._ctx(), exc_info=True)
                self.pending, self.inflight, self.info.run_state = None, p.InFlight(), "error"
                try:
                    await self.durable(p.RunState, state="error")
                    await self.durable(p.Notice, level="error", text="run stopped unexpectedly")
                except Exception:
                    pass

    async def _turn(self, fn) -> None:
        try:
            await fn()
        except Exception as e:
            await self.durable(p.Notice, level="error", text=f"{type(e).__name__}: {e}")
        if self.thoughts:  # the run's thinking is over: its last lines, then the summarizer goes
            t, self.thoughts = self.thoughts, None
            await t.close(wait=0 if self.state == "aborting" else 8.0)
        self.inflight = p.InFlight()
        agent = self.session.agent
        if self.state == "aborting":
            agent.clear_queues()
            await self.set_state("idle")
            await self.durable(p.Notice, level="warning", text=self.stop_note)
            log.info("run end", extra={**self._ctx(), "state": "aborted", "note": self.stop_note})
            self.stop_note = "run aborted"
            return
        last = agent.messages[-1] if agent.messages else None
        await self.set_state("error" if last and last.role == "assistant" and last.stop_reason == "error" else "idle")
        log.info("run end", extra={**self._ctx(), "state": self.state})
        if agent.follow_ups:  # came in after the loop decided to stop
            await self.start(agent.follow_ups.pop(0).content, fresh=False)

    async def _images_fit(self, names: list[str]) -> None:
        """One message's pictures together stay under MAX_REQUEST_IMAGE_BYTES (the web app checks the same): over it, refuse."""
        a, total = self.session.agent, 0
        for n in names:
            try:
                total += len(await a.env.read_bytes(os.path.join(a.cwd, n)))
            except Exception:
                continue  # missing: the run says so to the model
        if total > MAX_REQUEST_IMAGE_BYTES:
            raise HTTPException(413, f"pictures in one message must be under {MAX_REQUEST_IMAGE_BYTES // 1_000_000} MB together")

    async def command(self, c) -> None:
        if isinstance(c, (p.Prompt, p.FollowUp, p.Steer)):
            picked = list(dict.fromkeys(getattr(c, "skills", [])))
            if picked and self.has_skills:
                await self.mgr.uskills.load(self.user_id)
            if bad := [n for n in picked if n not in self.enabled_skills()]:
                raise HTTPException(400, f"skill not available: {', '.join(bad)}")
            if not self.busy:
                await self._images_fit(getattr(c, "images", []))
                await self.start(c.text, images=getattr(c, "images", []), skills=picked, effort=getattr(c, "effort", None))
            elif len(self.session.agent.steering) + len(self.session.agent.follow_ups) >= MAX_QUEUED:
                raise HTTPException(429, f"{MAX_QUEUED} messages already queued")
            elif isinstance(c, p.Steer):
                self.session.steer(c.text)
            else:
                self.session.follow_up(c.text)
        elif isinstance(c, p.Abort):
            if self.busy and self.state != "aborting":
                await self.set_state("aborting")
                self.session.abort()
        elif isinstance(c, p.Approve):
            if not self.pending or self.pending.call_id != c.call_id or self.answer.done():
                raise HTTPException(409, "no pending approval with that call_id")
            self.answer.set_result(c.decision)
        elif isinstance(c, (p.Compact, p.Continue)):
            if self.busy:
                raise HTTPException(409, f"cannot {c.type} while the session is {self.state}")
            await self.start(self.session.compact if isinstance(c, p.Compact) else self.session.continue_)



class SessionManager:
    def __init__(self, settings: dict, store, sandbox, stream_fn):
        self.settings, self.store, self.sandbox, self.stream_fn = settings, store, sandbox, stream_fn
        self.keys = take_keys(settings)
        # not a secret to mask in chats, and never editable at runtime: only from <data_dir>/.env or the env
        self.admin_emails = {e.strip().lower() for e in self.keys.pop("ADMIN_EMAILS", "").split(",") if e.strip()}
        self.conns = Connections(settings, store, self.keys)
        # signs the picture links of answers (/api/image); from SIMP_SECRET_KEY, which Connections made sure exists
        self.image_key = hashlib.sha256(b"simp-image:" + self.keys["SIMP_SECRET_KEY"].encode()).digest()
        self.tools_seen: dict[str, dict] = dict()  # user -> app -> tool -> needs approval (portal detail page)
        self.uskills: UserSkills | None = None  # set by create_app (needs the workspace store)
        self.limits = budget.limits(settings)
        self.redact = RedactSecrets()  # same mask for memory_write content (RedactSecrets never sees tool args)
        self.redact.setup(None, {"secrets": list(self.keys.values())})
        self.mem_root = Path(settings["data_dir"]) / "memory"  # Markdown facts: <user>/<agent>/*.md
        self.mem_log = MemoryLog(self.mem_root / "log.db")
        self.runs: dict[str, Run] = dict()
        self.last_used: dict[str, float] = dict()
        self.idle_s = settings.get("idle_minutes", 15) * 60
        self.cap = settings.get("max_open_sessions", 8)
        self.lock = asyncio.Lock()  # ponytail: one lock for loading runs; per-session locks if it ever matters

    def paused(self) -> bool:
        return (Path(self.settings["data_dir"]) / "PAUSED").exists()

    def api_key_for(self, model: Model):
        name = model.api_key_env or ("OPENAI_API_KEY" if model.api.startswith("openai") else "ANTHROPIC_API_KEY")
        return lambda provider: self.keys.get(name)

    async def get(self, user: dict, sid: str) -> Run:
        row = await self.store.get_session(user["id"], sid)
        if row is None:
            raise HTTPException(404, "no such session")
        async with self.lock:
            if sid not in self.runs:
                if len(self.runs) >= self.cap:
                    lru = min((s for s, r in self.runs.items() if self.evictable(r)), key=self.last_used.get, default=None)
                    if lru is None:
                        raise HTTPException(503, "too many active sessions, try again later")
                    await self.evict(lru)
                env = await self.sandbox.open(row["sandbox_ref"], row["user_id"])
                self.runs[sid] = Run(self, row, env, await self.store.entries(user["id"], sid))
                await self.runs[sid].recover()
            self.last_used[sid] = time.monotonic()
        return self.runs[sid]

    def evictable(self, run: Run) -> bool:
        return (not run.busy and not run.subs and (run.task is None or run.task.done())
                and (run.title_task is None or run.title_task.done()))

    async def evict(self, sid: str) -> None:
        """Free RAM and the container; files and log stay, the next get reloads from the store."""
        run = self.runs.pop(sid)
        self.last_used.pop(sid, None)
        await self.close_run(run)

    async def close_run(self, run: Run, ref: str | None = None) -> None:
        """Close MCP connections (they hold tokens and HTTP streams), then the sandbox."""
        try:
            await asyncio.wait_for(run.session.shutdown(), 10)
        except Exception as e:
            log.warning("session shutdown failed: %s", type(e).__name__, extra={"session": run.sid})
        await self.sandbox.close(ref or run.ref)

    def portals_changed(self, user_id: str) -> None:
        """The user's portals changed: open runs reload them before their next turn; a running turn can't use them."""
        for run in self.runs.values():
            if run.user_id == user_id:
                run.mcp.stale = True

    async def evict_idle(self) -> None:
        async with self.lock:
            now = time.monotonic()
            for sid, run in list(self.runs.items()):
                if self.evictable(run) and now - self.last_used.get(sid, 0) >= self.idle_s:
                    await self.evict(sid)
        if hasattr(self.sandbox, "stop_idle"):  # the user's container: idle across all their sessions
            await self.sandbox.stop_idle()

    async def evict_loop(self, every: float) -> None:
        while True:
            await asyncio.sleep(every)
            try:
                await self.evict_idle()
            except Exception:
                log.exception("idle eviction failed")

    async def drop(self, sid: str, ref: str) -> None:
        """Stop the run (if loaded) and close its sandbox. Files stay: the workspace is the user's, not the session's."""
        run = self.runs.pop(sid, None)
        self.last_used.pop(sid, None)
        if run and run.title_task and not run.title_task.done():  # deleted: no title call, no write to a gone session
            run.title_task.cancel()
            await asyncio.gather(run.title_task, return_exceptions=True)
        if run and run.task and not run.task.done():
            run.session.abort()
            run.task.cancel()
            await asyncio.gather(run.task, return_exceptions=True)
        if run:
            await self.close_run(run, ref)
        else:
            await self.sandbox.close(ref)

    def info(self, row: dict) -> p.SessionInfo:
        r = self.runs.get(row["id"])
        return p.SessionInfo(id=row["id"], title=row["title"] or "", created=row["created"] or 0, run_state=r.state if r else "idle")


def take_keys(settings: dict) -> dict:
    """Model keys from <data_dir>/.env and the process env. Removed from os.environ so sandboxed commands never see them."""
    names = ({pr.get("api_key_env") for pr in settings["profiles"].values()} | {"OPENAI_API_KEY", "ANTHROPIC_API_KEY",
             "SIMP_SECRET_KEY", "E2B_API_KEY", "TAVILY_API_KEY", "PIXABAY_API_KEY", "ADMIN_EMAILS"} | {settings.get("workspace", dict()).get(k, d) for k, d in (
             ("access_key_env", "S3_ACCESS_KEY_ID"), ("secret_key_env", "S3_SECRET_ACCESS_KEY"))} | {a.get(k) for a in providers(settings).values() for k in ("client_id_env", "client_secret_env")})
    keys = dict()
    f = Path(settings["data_dir"]) / ".env"
    if f.exists():
        for line in f.read_text().splitlines():
            k, sep, v = line.partition("=")
            if sep and not line.lstrip().startswith("#"):
                keys[k.strip()] = v.strip().strip("'\"")
    for n in names - {None}:
        if n in os.environ:
            keys.setdefault(n, os.environ.pop(n))
    return {k: v for k, v in keys.items() if v}  # an empty value is no key
