"""Thought summaries: a small model narrates the agent's reasoning for the UI, alongside the run.

One summarizer per run, one multi-turn conversation:
  system: what to do + the user's request
  user: reasoning piece 1      assistant: summary 1
  user: reasoning piece 2      assistant: summary 2 ...
The first piece of each step is cut short so its line shows up fast; later pieces wait for about a thousand tokens.
Summaries are shown in the chat only: the agent's own messages never see them.
"""
from __future__ import annotations

import asyncio
import logging

from simp_agent.ai import AssistantMessage, TextContent, UserMessage

log = logging.getLogger("simp.thoughts")

PROMPT = """You narrate, for the user, what an AI assistant is thinking while it works on their request.

The user asked:
<request>
{request}
</request>

Each message you get is the next piece of the assistant's private reasoning. Reply with one short phrase, at most 8
words, saying what it is doing now, in terms of the user's goal ("Checking the Tết dates", "Planning ten slides",
"Drawing lanterns for the cover"). Write in the language of the user's request. No details, lists, colours or file names.
No preamble, no quotes, no full stop, no "The assistant"; do not repeat an earlier line: say what is new."""

FIRST, NEXT, REST, KEEP, MAX_PIECE = 240, 4000, 120, 6, 8000


class ThoughtSummarizer:
    def __init__(self, run, request: str):
        self.run, self.system = run, PROMPT.format(request=request[:4000])
        self.history: list = []
        self.bufs: dict[str, str] = {}  # msg_id -> reasoning not yet summarized (insertion order = time order)
        self.counts: dict[str, int] = {}  # msg_id -> summaries made
        self.ended: set[str] = set()
        self.wake = asyncio.Event()
        self.task = asyncio.create_task(self._loop())

    def feed(self, msg_id: str, delta: str) -> None:
        self.bufs[msg_id] = self.bufs.get(msg_id, "") + delta
        self.wake.set()

    def end(self, msg_id: str) -> None:
        """The step's reasoning is over (it writes text or the message ended): summarize what is left."""
        if msg_id in self.bufs and msg_id not in self.ended:
            self.ended.add(msg_id)
            self.wake.set()

    def _take(self) -> tuple[str, str] | None:
        for m, b in list(self.bufs.items()):
            n = self.counts.get(m, 0)
            if not n and len(b) >= FIRST:  # the step's first line: cut short, so it shows up fast
                cut = b.find(" ", FIRST)
                cut = len(b) if cut < 0 or cut > FIRST + 80 else cut
                self.bufs[m] = b[cut:]
                return m, b[:cut]
            if len(b) >= NEXT or (m in self.ended and b.strip() and (not n or len(b) >= REST)):
                self.bufs[m] = ""
                return m, b[-MAX_PIECE:]
            if m in self.ended:  # nothing (worth) saying left for this step
                del self.bufs[m]
                continue
            return None  # an earlier step still thinking: keep time order
        return None

    async def _loop(self) -> None:
        while True:
            await self.wake.wait()
            self.wake.clear()
            while piece := self._take():
                await self._summarize(*piece)

    async def _summarize(self, msg_id: str, text: str) -> None:
        msgs = [*self.history, UserMessage(text)]
        try:
            line = " ".join((await self.run.small_call(self.system, "", max_tokens=200, messages=msgs, whole=True)).split())
        except Exception as e:  # a missed line is fine: the raw reasoning is still there
            log.warning("thought summary failed: %s", e, extra={"session": self.run.sid})
            return
        if not line:
            return
        self.counts[msg_id] = self.counts.get(msg_id, 0) + 1
        self.history = [*msgs, AssistantMessage(content=[TextContent(text=line)])][-2 * KEEP:]
        await self.run.on_thought(msg_id, line)

    async def close(self, wait: float = 8.0) -> None:
        """Run over: say what is left (briefly), then stop."""
        for m in list(self.bufs):
            self.end(m)
        try:
            async with asyncio.timeout(wait):
                while self.bufs and not self.task.done():
                    await asyncio.sleep(0.1)
        except TimeoutError:
            pass
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
