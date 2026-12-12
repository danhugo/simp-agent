"""Agent layer: the generic loop + a thin stateful Agent. Knows nothing about coding."""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import inspect
import os
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import jsonschema

from .. import ai
from ..ai import AssistantMessage, CompactionEntry, Context, CustomEntry, Model, ToolResultMessage, UserMessage
from .compaction import build_view
from .env import ExecutionEnv, LocalEnv


@dataclass
class AgentTool(ai.Tool):
    execute: Callable[[dict, "ToolContext"], Awaitable[str]] | None = None  # (args, ctx) -> text
    prepare_arguments: Callable[[dict], dict] | None = None  # raw args -> args, before validation (pi prepareArguments)
    parallel: bool = False  # read-only: runs at the same time as the other read-only calls next to it in one message
    intent: bool = True  # offered the `intent` argument; False where the chat already shows enough (a path, a query)


@dataclass
class ToolContext:
    cancel: asyncio.Event
    env: ExecutionEnv
    cwd: str
    on_update: Callable[[str], Awaitable[None]]  # emits tool_execution_update (progress for the UI)
    state: dict = field(default_factory=dict)  # per-agent tool state (edit's read hashes); lives as long as the Agent
    images: list = field(default_factory=list)  # pictures for the next LLM call [(name, data URL)]; `read` of an image adds one
    vision: bool = False  # the model can look at images
    messages: list = field(default_factory=list)  # a tool may add messages here: they go in right after this turn's tool results


MAX_REQUEST_IMAGE_BYTES = 20_000_000  # all pictures in one LLM request together (base64 included)
PRUNE_TO_BYTES = MAX_REQUEST_IMAGE_BYTES // 4  # over the cap, prune down to a quarter: each prune costs the cache once, so prune rarely


def prune_pictures(messages: list) -> bool:
    """Over MAX_REQUEST_IMAGE_BYTES of pictures in history: drop the oldest attachments until PRUNE_TO_BYTES are left.
    Only the picture goes: its message keeps its text, with a note. Changes the messages in place; True if it pruned."""
    held = [m for m in messages if getattr(m, "images", None)]
    total = sum(len(u) for m in held for u in m.images)
    if total <= MAX_REQUEST_IMAGE_BYTES:
        return False
    for m in held:
        if total <= PRUNE_TO_BYTES:
            break
        total -= sum(len(u) for u in m.images)
        m.images = []
        m.content += " [picture removed to save room; read the file again to see it]"
    return True

async def _maybe_await(r):
    return await r if inspect.isawaitable(r) else r


async def _no_prepare(messages):
    return None


async def _view(messages):  # Agent default: honor CompactionEntry markers in history, never compact
    return build_view(messages)


@dataclass
class LoopConfig:
    model: Model
    tools: list = field(default_factory=list)
    get_tools: Callable[[], list] | None = None  # re-read every turn (wins over tools); changes are told to the model
    declared_tools: list | None = None  # tool names the model was last told about; None = not yet (no note)
    convert_to_llm: Callable[[list], list] = lambda m: m
    transform_context: Callable[[list], list] = lambda m: m
    stream_fn: Callable = ai.stream  # swap for a fake in tests
    get_steering: Callable[[], list] = lambda: []  # messages typed while working; read after each tool batch
    get_follow_up: Callable[[], list] = lambda: []  # read only when the loop would otherwise stop
    # history -> LLM view (or None = use history). Called before every LLM call; must not mutate history.
    prepare_next_turn: Callable[[list], Awaitable[list | None]] = _no_prepare
    # provider -> key (sync or async), called before EVERY LLM call so OAuth tokens can refresh. None = provider env vars.
    get_api_key: Callable[[str], Any] | None = None
    env: ExecutionEnv = field(default_factory=LocalEnv)
    cwd: str = field(default_factory=os.getcwd)
    # (call, ctx) -> None to run the tool, or a deny reason string (pi beforeToolCall). Sync or async.
    before_tool_call: Callable[[ai.ToolCall, "ToolContext"], Any] | None = None
    # (call, result, ctx) -> new ToolResultMessage or None to keep it (pi afterToolCall). Also runs after a deny.
    after_tool_call: Callable[[ai.ToolCall, ToolResultMessage, "ToolContext"], Any] | None = None
    tool_state: dict = field(default_factory=dict)  # handed to every ToolContext as ctx.state
    # pictures for THIS run only [(name, data URL)]: sent with every LLM call of the run, never kept in history
    images: list = field(default_factory=list)


async def api_key_opts(get_api_key, model) -> dict:
    """Only get_api_key gives the key. None/missing -> providers emit "no API key" (they never read env)."""
    return {"api_key": await _maybe_await(get_api_key(model.provider))} if get_api_key else {}


INTENT = "intent"  # every tool gets it: the model says what this call does, the UI shows it instead of the tool name
_INTENT = {"type": "string", "description": "What this call does, for the user: under 10 words, the user's language, "
                                            "no tool names (e.g. 'Reading the sales report')"}


def with_intent(t):
    """The tool as sent to the model: its schema plus the optional `intent` (unless it has its own)."""
    props = (t.parameters or dict()).get("properties", dict())
    if INTENT in props or getattr(t, "intent", True) is False:
        return t
    return dataclasses.replace(t, parameters={**(t.parameters or {"type": "object"}), "properties": {**props, INTENT: _INTENT}})


async def run_tool(tools: list, call: ai.ToolCall, ctx: ToolContext) -> ToolResultMessage:
    def err(text):
        return ToolResultMessage(call.id, call.name, text, is_error=True)

    tool = next((t for t in tools if t.name == call.name), None)
    if tool is None:
        return err(f"Tool {call.name} not found")
    args = call.arguments  # the call keeps its intent (the chat shows it); the tool never sees it
    if isinstance(args, dict) and INTENT in args and INTENT not in (tool.parameters or dict()).get("properties", dict()):
        args = {k: v for k, v in args.items() if k != INTENT}
    try:
        if tool.prepare_arguments:
            args = tool.prepare_arguments(args)
        jsonschema.validate(args, tool.parameters)
    except jsonschema.ValidationError as e:
        return err(f"Invalid arguments for {call.name}: {e.message}")
    except Exception as e:
        return err(f"prepare_arguments failed: {type(e).__name__}: {e}")
    try:
        return ToolResultMessage(call.id, call.name, await tool.execute(args, ctx))
    except Exception as e:
        return err("Interrupted by the user" if ctx.cancel.is_set() else f"{type(e).__name__}: {e}")


def _aborted() -> AssistantMessage:
    return AssistantMessage(stop_reason="aborted", error="aborted")


async def _emit_all(subs: list, e: dict) -> None:
    for f in subs:
        r = f(e)
        if inspect.isawaitable(r):
            await r


async def _stream(stream_fn, model, ctx, cancel: asyncio.Event, opts: dict):
    """Yield provider events; on cancel, close the provider stream (ends the HTTP request) and stop."""
    if cancel.is_set():  # aborted before the call (e.g. while the run was being prepared): don't call the model
        return
    it = stream_fn(model, ctx, **opts).__aiter__()
    stop = asyncio.ensure_future(cancel.wait())
    try:
        while True:
            nxt = asyncio.ensure_future(it.__anext__())
            await asyncio.wait({nxt, stop}, return_when=asyncio.FIRST_COMPLETED)
            if not nxt.done():
                nxt.cancel()  # raises CancelledError inside the generator -> its `async with` closes the stream
                await asyncio.gather(nxt, return_exceptions=True)
                return
            try:
                yield nxt.result()
            except StopAsyncIteration:
                return
    finally:
        stop.cancel()
        await it.aclose()


async def agent_loop(
    system_prompt: str,
    messages: list,
    prompts: list,
    config: LoopConfig,
    emit: Callable[[dict], Any] = lambda e: None,  # sync or async
    cancel: asyncio.Event | None = None,
) -> list:
    """Run until the assistant stops calling tools. Mutates `messages`, returns the new ones."""
    cancel = cancel or asyncio.Event()
    new = list()

    async def send(e):
        await _emit_all([emit], e)

    async def add(m):
        messages.append(m)
        new.append(m)
        await send({"type": "message_start", "message": m})
        await send({"type": "message_end", "message": m})

    await send({"type": "agent_start"})
    for p in prompts:
        await add(p)
    pending, has_calls, msg, nudged = config.get_steering(), True, None, False
    config.tool_state.pop("waiting_user", None)  # a tool sets it when the next step is the user's (e.g. log in somewhere)
    while True:
        while has_calls or pending:
            await send({"type": "turn_start"})
            for p in pending:
                await add(p)
            pending = []
            msg = await _llm_turn(system_prompt, messages, config, cancel, send, add)
            await add(msg)
            calls = msg.tool_calls()
            if msg.stop_reason in ("error", "aborted"):
                return await _end(send, msg, new)
            extra = list()  # messages tools added (ctx.messages), placed after all the tool results

            async def execute(call) -> ToolResultMessage:
                if cancel.is_set():  # Stopped: still close the rest, so the UI shows them ended (not running forever)
                    result = ToolResultMessage(call.id, call.name, "Interrupted by the user", True)
                    await send({"type": "tool_execution_start", "call": call})
                    await send({"type": "tool_execution_end", "call": call, "result": result})
                    return result
                if msg.stop_reason == "length":  # args may be cut off: never run them
                    return ToolResultMessage(call.id, call.name, "Tool call was truncated (max tokens); not executed", True)
                await send({"type": "tool_execution_start", "call": call})
                on_update = functools.partial(lambda c, text: send({"type": "tool_execution_update", "call": c, "text": text}), call)
                ctx = ToolContext(cancel, config.env, config.cwd, on_update, config.tool_state, config.images, config.model.vision, extra)
                deny = await _maybe_await(config.before_tool_call(call, ctx)) if config.before_tool_call else None
                if deny is not None:
                    result = ToolResultMessage(call.id, call.name, f"User denied: {deny}", is_error=True)
                else:
                    result = await run_tool(_tools(config), call, ctx)
                if config.after_tool_call:
                    result = await _maybe_await(config.after_tool_call(call, result, ctx)) or result
                await send({"type": "tool_execution_end", "call": call, "result": result})
                return result

            # like Claude Code: read-only calls next to each other run at once; anything else runs alone, in order.
            # Results go into history in call order either way.
            ro = {t.name for t in _tools(config) if t.parallel}
            i = 0
            while i < len(calls):
                j = i + 1
                if calls[i].name in ro:
                    while j < len(calls) and calls[j].name in ro:
                        j += 1
                for result in await asyncio.gather(*(execute(c) for c in calls[i:j])):
                    await add(result)
                i = j
            for m in extra if not cancel.is_set() else []:
                await add(m)
            if cancel.is_set():
                msg = _aborted()
                await add(msg)
                return await _end(send, msg, new)
            await send({"type": "turn_end", "message": msg})
            has_calls, pending = bool(calls), config.get_steering()
        pending = config.get_follow_up()
        if not pending and not nudged and msg is not None and not config.tool_state.get("waiting_user") and unfinished(msg):
            nudged, pending = True, [UserMessage(CONTINUE)]  # it announced work and stopped: once, ask it to do it
        if not pending:
            break
    await send({"type": "agent_end", "messages": new})
    return new


async def _end(send, msg, new) -> list:
    await send({"type": "turn_end", "message": msg})
    await send({"type": "agent_end", "messages": new})
    return new


def _tools(config) -> list:
    return config.get_tools() if config.get_tools else config.tools


CONTINUE = ("(automatic) You stopped after saying what you would do, without doing it. Do it now with your tools; "
            "do not describe the plan again.")
_PROMISE = re.compile(r"\b(let me(?! know)|let's|i'll|i will|i'm going to|i am going to|now i|next,? i)\b", re.I)


def unfinished(msg: AssistantMessage) -> bool:
    """A turn that ends announcing work instead of doing it (some models stop after a plan): cut off by max tokens with
    no tool call, or a last sentence like "Let me plan the slides." A real answer to the user is left alone."""
    if msg.tool_calls() or msg.stop_reason in ("error", "aborted"):
        return False
    if msg.stop_reason == "length":
        return True
    tail = msg.text().strip()[-400:]
    return bool(tail) and not tail.endswith("?") and bool(_PROMISE.search(tail))


async def _llm_turn(system_prompt, messages, config, cancel, send, add) -> AssistantMessage:
    """prepare_next_turn hook -> steering poll (the hook may be slow) -> tool change note -> one LLM call.
    system_prompt may be a str or a () -> str (sync or async), rebuilt every turn."""
    view = await config.prepare_next_turn(messages)
    view = list(messages if view is None else view)
    for p in config.get_steering():
        await add(p)
        view.append(p)
    tools = list(_tools(config))
    names = [t.name for t in tools]
    if config.declared_tools is not None and names != config.declared_tools:  # pi declareToolChanges
        added = [n for n in names if n not in config.declared_tools]
        removed = [n for n in config.declared_tools if n not in names]
        if added or removed:
            note = UserMessage(f"<system-reminder>Tools added: {', '.join(added) or 'none'}; "
                               f"removed: {', '.join(removed) or 'none'}</system-reminder>", meta=True)  # for the model, not the chat
            await add(note)  # in history, so replay and the prompt cache see the same thing
            view.append(note)
    config.declared_tools = names
    if callable(system_prompt):
        system_prompt = await _maybe_await(system_prompt())
    if config.images and config.model.vision:
        # the pictures stay in history where they were shown: dropping one later would cost the whole prompt cache
        pics = UserMessage(f"[Pictures: {', '.join(n for n, _ in config.images)}]", images=[u for _, u in config.images], meta=True)
        await add(pics)
        view.append(pics)
    prune_pictures(messages)  # history over the cap: the oldest pictures leave (their text stays)
    prune_pictures(view)  # a view may hold other copies (a compacted context)
    llm_msgs = ai.transform_messages(config.convert_to_llm(config.transform_context(view)))
    config.images.clear()  # in place: tools hold this list; the pictures now live in history
    msg = partial = None
    opts = await api_key_opts(config.get_api_key, config.model)
    async for ev in _stream(config.stream_fn, config.model, Context(system_prompt, llm_msgs, [with_intent(t) for t in tools]), cancel, opts):
        await send({"type": "message_update", "event": ev})
        partial = ev.get("partial", partial)
        if ev["type"] in ("done", "error"):
            msg = ev["message"]
    if msg is None:  # aborted mid-stream: keep partial content
        msg = partial or _aborted()
        msg.stop_reason, msg.error = "aborted", "aborted"
    return msg


class Agent:
    """prompt() raises while a run is active: a UI should call steer() or follow_up() then.
    Queued messages survive abort(); they wait for the next prompt() or clear_queues()."""

    def __init__(self, system_prompt: str, model: Model, tools: list, stream_fn: Callable = ai.stream,
                 get_api_key: Callable[[str], Any] | None = None, env: ExecutionEnv | None = None, cwd: str | None = None,
                 messages: list | None = None, prepare_next_turn: Callable[[list], Awaitable[list | None]] = _view,
                 before_tool_call: Callable | None = None, after_tool_call: Callable | None = None):
        self.system_prompt, self.model, self.tools, self.stream_fn = system_prompt, model, tools, stream_fn
        self.get_api_key, self.env, self.cwd = get_api_key, env or LocalEnv(), cwd or os.getcwd()
        self.prepare_next_turn, self.before_tool_call, self.after_tool_call = prepare_next_turn, before_tool_call, after_tool_call
        self.tool_state = dict()  # ctx.state for tools, kept across runs (edit: file hashes this session read)
        self.declared_tools = None  # tool names the model was told about (for the "Tools added/removed" note)
        self.steering, self.follow_ups = list(), list()
        self.steering_mode = self.follow_up_mode = "one-at-a-time"  # or "all"
        self.messages = list(messages or [])  # saved history (CompactionEntry markers included)
        self.is_streaming = False
        self._subs = list()
        self._cancel = asyncio.Event()

    def subscribe(self, fn: Callable[[dict], Any]) -> Callable[[], None]:
        self._subs.append(fn)
        return lambda: self._subs.remove(fn)

    def steer(self, text: str) -> None:
        self.steering.append(UserMessage(text))

    def follow_up(self, text: str) -> None:
        self.follow_ups.append(UserMessage(text))

    def clear_queues(self) -> None:
        self.steering.clear()
        self.follow_ups.clear()

    def has_queued(self) -> bool:
        return bool(self.steering or self.follow_ups)

    @staticmethod
    def _take(queue: list, mode: str) -> list:
        n = len(queue) if mode == "all" else min(1, len(queue))
        out = queue[:n]
        del queue[:n]
        return out

    def abort(self) -> None:
        """Stop the current run. A no-op when idle, so a stale abort can't kill the next prompt."""
        if self.is_streaming:
            self._cancel.set()

    def _abort_upcoming(self) -> None:
        """Abort even before the run starts (a session is still preparing it): the run will see it at once."""
        self._cancel.set()

    async def prompt(self, text: str, extra: list = (), images: list = ()) -> list:
        """extra: more messages sent with the prompt (e.g. from a plugin). images: [(name, data URL)] the model sees
        in the first call only (history keeps the text, which names the files)."""
        return await self._run([UserMessage(text), *extra], images)

    async def continue_(self) -> list:
        """Run from the existing history with no new message (pi agentLoopContinue). A trailing error turn is
        skipped (the LLM view drops it), so a host can retry after an error."""
        skip = lambda m: isinstance(m, (CompactionEntry, CustomEntry)) or (m.role == "assistant" and m.stop_reason == "error")  # noqa: E731
        last = next((m for m in reversed(self.messages) if not skip(m)), None)
        if last is None or last.role not in ("user", "tool_result"):
            raise ValueError(f"Cannot continue: last message must be user or tool_result, got {last and last.role}")
        return await self._run([])

    async def _run(self, prompts: list, images: list = ()) -> list:
        if self.is_streaming:
            raise RuntimeError("Agent is already processing a prompt; wait for it or call abort() first")
        # not reset here: an abort that came while a session was still preparing this run must stick
        self.is_streaming = True
        for k in [k for k in self.tool_state if k.startswith("deck_")]:  # per-turn counters (builds, looks): a new turn
            del self.tool_state[k]
        start = len(self.messages)
        try:
            cfg = LoopConfig(
                self.model,
                get_tools=lambda: self.tools,
                declared_tools=self.declared_tools,
                stream_fn=self.stream_fn,
                get_steering=lambda: self._take(self.steering, self.steering_mode),
                get_follow_up=lambda: self._take(self.follow_ups, self.follow_up_mode),
                prepare_next_turn=self.prepare_next_turn,
                get_api_key=self.get_api_key,
                env=self.env,
                cwd=self.cwd,
                before_tool_call=self.before_tool_call,
                after_tool_call=self.after_tool_call,
                tool_state=self.tool_state,
                images=list(images),
            )
            emit = lambda e: _emit_all(self._subs, e)  # noqa: E731
            try:
                return await agent_loop(self.system_prompt, self.messages, prompts, cfg, emit, self._cancel)
            finally:
                self.declared_tools = cfg.declared_tools
        except Exception as e:  # e.g. a subscriber raised: end the run cleanly with an error message
            self.messages.append(AssistantMessage(stop_reason="error", error=f"{type(e).__name__}: {e}"))
            return self.messages[start:]
        finally:
            self.is_streaming = False
            self._cancel = asyncio.Event()  # fresh for the next run
