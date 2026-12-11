import asyncio

from simp_server import thoughts
from simp_server.thoughts import ThoughtSummarizer


class FakeRun:
    sid = "s"

    def __init__(self):
        self.calls, self.lines = [], []

    async def small_call(self, system, text, max_tokens=2000, messages=None, whole=False):
        self.calls.append([m.content if isinstance(m.content, str) else m.content[0].text for m in messages])
        await asyncio.sleep(0)
        return f"line {len(self.calls)}"

    async def on_thought(self, msg_id, text):
        self.lines.append((msg_id, text))


async def test_first_piece_is_short_then_bigger_and_rest_on_end():
    run = FakeRun()
    t = ThoughtSummarizer(run, "make a deck")
    word = "think "
    t.feed("m1", word * 50)  # 300 chars: the first line is cut at ~240
    await asyncio.sleep(0.05)
    assert len(run.calls) == 1 and len(run.calls[0][-1]) <= thoughts.FIRST + 80
    t.feed("m1", word * 100)  # 600 more: under NEXT, waits
    await asyncio.sleep(0.05)
    assert len(run.calls) == 1
    t.end("m1")  # reasoning over: the rest is said
    await asyncio.sleep(0.05)
    assert len(run.calls) == 2
    # multi-turn: piece 1, summary 1, piece 2
    assert run.calls[1][1] == "line 1" and len(run.calls[1]) == 3
    assert "make a deck" in t.system
    assert run.lines == [("m1", "line 1"), ("m1", "line 2")]
    await t.close()


async def test_short_step_still_gets_one_line_and_close_drains():
    run = FakeRun()
    t = ThoughtSummarizer(run, "hi")
    t.feed("m1", "short thought")
    await asyncio.sleep(0.05)
    assert run.calls == []
    await t.close()
    assert run.lines == [("m1", "line 1")]
