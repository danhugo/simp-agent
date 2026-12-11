"""Pictures: the model sees them during the run only; history keeps text; `read` of an image attaches it
(a model without vision gets a helper's description instead)."""
from __future__ import annotations

import base64

from simp_agent.agent import LoopConfig, agent_loop
from simp_agent.agent.env import LocalEnv
from simp_agent.ai import AssistantMessage, Model, TextContent, ToolCall, UserMessage
from simp_agent.ai.providers.openai_completions import to_openai
from simp_agent.coding.tools import make_tools
from simp_agent.testing import FakeProvider

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
DONE = AssistantMessage([TextContent("a cat")])


def read_call(path):
    return AssistantMessage([ToolCall("r1", "read", {"path": path})], stop_reason="tool_use")


async def run(tmp_path, replies, vision=True, images=()):
    (tmp_path / "cat.png").write_bytes(PNG)
    fake = FakeProvider(*replies)
    history = []
    cfg = LoopConfig(Model(vision=vision), make_tools(), stream_fn=fake, env=LocalEnv(), cwd=str(tmp_path), images=list(images))
    await agent_loop("sys", history, [UserMessage("what is this? [Attached files in the workspace: cat.png]")], cfg)
    return fake, history


async def test_attached_picture_stays_where_it_was_shown(tmp_path):
    # dropping a picture later would cost the whole prompt cache (measured on GLM: 0 tokens cached), so it stays
    url = "data:image/png;base64," + base64.b64encode(PNG).decode()
    fake, history = await run(tmp_path, [read_call("notes.txt"), DONE], images=[("cat.png", url)])
    first = fake.messages[0][-1]
    assert first.images == [url] and "cat.png" in first.content
    assert fake.messages[1][len(fake.messages[0]) - 1].images == [url]  # same place in the next call: the prefix holds
    pics = [m for m in history if getattr(m, "images", None)]
    assert len(pics) == 1 and pics[0].meta  # kept for the model, not shown in the chat


class Helper:
    def __init__(self, reply="## cat.png\na cat"):
        self.calls, self.reply = [], reply

    async def __call__(self, system, text, images):
        self.calls.append((text, images))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


async def read_with(tmp_path, args, helper, vision=False):
    (tmp_path / "cat.png").write_bytes(PNG)
    (tmp_path / "dog.png").write_bytes(PNG + b"dog")
    fake = FakeProvider(AssistantMessage([ToolCall("r1", "read", args)], stop_reason="tool_use"), DONE)
    history = []
    cfg = LoopConfig(Model(vision=vision), make_tools(), stream_fn=fake, env=LocalEnv(), cwd=str(tmp_path),
                     tool_state={"look": helper} if helper else {})
    await agent_loop("sys", history, [UserMessage("look")], cfg)
    if not vision:  # a model that cannot see: the helper looks, only its words come back
        assert not any(getattr(m, "images", None) for sent in fake.messages for m in sent)
    read_with.fake = fake
    return next(m for m in history if m.role == "tool_result").content


async def test_a_vision_model_sees_read_pictures_itself_next_step(tmp_path):
    h = Helper()
    out = await read_with(tmp_path, {"paths": ["cat.png", "dog.png"]}, h, vision=True)
    assert not h.calls and "Attached cat.png, dog.png" in out
    sent = read_with.fake.messages[1]
    assert len(sent[-1].images) == 2  # on the next call, after the tool result
    assert not any(getattr(m, "images", None) for m in read_with.fake.messages[0])


async def test_read_images_one_helper_call_with_prompt(tmp_path):
    h = Helper("## cat.png\nA\n## dog.png\nB")
    out = await read_with(tmp_path, {"paths": ["cat.png", "dog.png"], "prompt": "colors?"}, h)
    assert out == "## cat.png\nA\n## dog.png\nB" and len(h.calls) == 1
    text, images = h.calls[0]
    assert "1) cat.png, 2) dog.png" in text and "Question: colors?" in text and len(images) == 2


async def test_read_image_default_question_and_fresh_file(tmp_path):
    h = Helper()
    await read_with(tmp_path, {"path": "cat.png"}, h)
    assert "Describe each picture" in h.calls[0][0]


async def test_read_image_errors_are_one_line(tmp_path):
    out = await read_with(tmp_path, {"paths": ["cat.png", "gone.png"]}, Helper(RuntimeError("refused")))
    assert out.startswith("Skipped gone.png:") and "Could not view cat.png: refused. Go on without looking" in out
    assert "no model here can view images" in await read_with(tmp_path, {"path": "cat.png"}, None)


async def test_paths_mix_text_files_and_images(tmp_path):
    (tmp_path / "a.txt").write_text("alpha")
    (tmp_path / "b.txt").write_text("beta")
    out = await read_with(tmp_path, {"paths": ["a.txt", "gone.txt", "b.txt", "cat.png"]}, Helper())
    assert "==> a.txt <==\n1\talpha" in out and "==> b.txt <==\n1\tbeta" in out
    assert "==> gone.txt <==\nError:" in out and "cat.png" in out


def test_openai_request_puts_the_picture_after_tool_results():
    msgs = to_openai("sys", [UserMessage("look", images=["data:image/png;base64,AAAA"])])
    assert msgs[-1]["content"][1] == {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}


def test_over_the_cap_the_oldest_pictures_leave_down_to_a_quarter(monkeypatch):
    import simp_agent.agent as agent
    monkeypatch.setattr(agent, "MAX_REQUEST_IMAGE_BYTES", 100)
    monkeypatch.setattr(agent, "PRUNE_TO_BYTES", 35)
    a, b, c = (UserMessage(f"[Pictures: {n}.png]", images=[n * k], meta=True) for n, k in (("a", 40), ("b", 40), ("c", 30)))
    assert not agent.prune_pictures([a, UserMessage("hi"), b])  # 80: under the cap, nothing moves
    assert agent.prune_pictures([a, UserMessage("hi"), b, c])  # 110: over, oldest first until <= 35 are left
    assert (a.images, b.images, c.images) == ([], [], ["c" * 30])
    assert a.content.startswith("[Pictures: a.png]") and "removed" in a.content  # the text about it stays
    assert not agent.prune_pictures([a, b, c])  # pruned once, it stays pruned: the cache holds again
