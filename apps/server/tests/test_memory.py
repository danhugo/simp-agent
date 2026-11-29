from __future__ import annotations

import asyncio
import tarfile

import aiosqlite
import httpx
from simp_agent.ai import AssistantMessage, TextContent, ToolCall
from simp_agent.testing import FakeProvider

from simp_server import protocol as p
from simp_server.server import create_app, load_settings
from simp_server.store import SqliteStore


def reply(text="done", calls=()):
    return AssistantMessage([TextContent(text), *calls], stop_reason="tool_use" if calls else "stop",
                            usage={"input": 10, "output": 5})


async def wait_for(cond):
    for _ in range(500):
        if cond():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("timeout")


SECRET = "sk-" + "a" * 30


async def test_backfill_idempotent(tmp_path):
    db = tmp_path / "simp.db"  # an old db: users + sessions, no agents, no sessions.agent_id
    async with aiosqlite.connect(db) as c:
        await c.executescript("CREATE TABLE users(id TEXT PRIMARY KEY, name TEXT UNIQUE, token_sha256 TEXT UNIQUE, "
                              "password TEXT, disabled INTEGER DEFAULT 0);"
                              "CREATE TABLE sessions(id TEXT PRIMARY KEY, user_id TEXT, title TEXT, profile TEXT, "
                              "sandbox_ref TEXT, created REAL, updated REAL);"
                              "INSERT INTO users(id, name) VALUES('u1', 'a');"
                              "INSERT INTO sessions(id, user_id) VALUES('s1', 'u1');")
    for _ in range(2):
        s = SqliteStore({"data_dir": str(tmp_path)})
        await s.open()
        agents = await s._all("SELECT id FROM agents WHERE user_id='u1'")
        assert len(agents) == 1
        assert (await s.get_session("u1", "s1"))["agent_id"] == agents[0]["id"]
        await s.close()


async def _app(tmp_path, stream, plugins=""):
    (tmp_path / "settings.toml").write_text(f'[profiles.test]\napi = "fake"\nmodel = "m"\n{plugins}')
    app = create_app(load_settings(tmp_path), stream)
    await app.state.mgr.store.open()
    return app, app.state.mgr


async def _chat(mgr, user, text):
    row = await mgr.store.add_session(user["id"], "test", "t")
    run = await mgr.get(user, row["id"])
    await run.command(p.Prompt(text=text))
    await wait_for(lambda: run.state == "idle" and run.task.done())


def _write(name, content, desc="d", level=3):
    return reply("", [ToolCall("c1", "memory_write", {"name": name, "content": content, "description": desc, "level": level})])


async def _close(mgr):
    mgr.mem_log.close()
    await mgr.store.close()


async def test_fact_from_chat_a_seen_in_chat_b(tmp_path):
    fp = FakeProvider(_write("likes-tea", "User likes tea.", "likes tea"), reply(), reply())
    app, mgr = await _app(tmp_path, fp)
    a = await mgr.store.user_by_token(await mgr.store.add_user("a"))
    await _chat(mgr, a, "remember")
    await _chat(mgr, a, "chat B")
    assert "likes-tea" in fp.ctxs[2].system_prompt and "likes tea" in fp.ctxs[2].system_prompt
    await _close(mgr)


async def test_agent_x_not_visible_to_agent_y(tmp_path):
    fp = FakeProvider(_write("likes-tea", "User likes tea.", "likes tea"), reply(), reply())
    app, mgr = await _app(tmp_path, fp, 'plugins = ["memory"]\n')  # "memory" in a profile: no crash, ignored
    s = mgr.store
    a = await s.user_by_token(await s.add_user("a"))
    b = await s.user_by_token(await s.add_user("b"))
    await _chat(mgr, a, "remember")
    await _chat(mgr, b, "other user")
    assert "likes-tea" not in fp.ctxs[2].system_prompt
    assert (tmp_path / "memory" / a["id"] / await s.default_agent(a["id"]) / "likes-tea.md").exists()
    await _close(mgr)


async def test_secret_masked_in_memory_write(tmp_path):
    fp = FakeProvider(_write("key", f"key {SECRET}", "a key"), reply())
    app, mgr = await _app(tmp_path, fp)
    a = await mgr.store.user_by_token(await mgr.store.add_user("a"))
    await _chat(mgr, a, "remember")
    text = "".join(f.read_text() for f in (tmp_path / "memory").rglob("*.md"))
    assert "[REDACTED]" in text and SECRET not in text
    await _close(mgr)


async def test_memory_chat_never_starts_sandbox(tmp_path):
    fp = FakeProvider(_write("likes-tea", "User likes tea.", "likes tea"), reply())
    app, mgr = await _app(tmp_path, fp)
    seen = set()

    class Spy:
        def __init__(self, env):
            self.env = env

        def __getattr__(self, n):
            seen.add(n)
            return getattr(self.env, n)

    inner = mgr.sandbox.open

    async def spy_open(*a):
        return Spy(await inner(*a))
    mgr.sandbox.open = spy_open
    a = await mgr.store.user_by_token(await mgr.store.add_user("a"))
    await _chat(mgr, a, "remember")
    assert (tmp_path / "memory").exists() and not seen - {"root", "after_tool"}
    await _close(mgr)


def test_backup_includes_memory(tmp_path):
    from simp_server import ops
    d = tmp_path / "data"
    (d / "memory" / "u" / "a").mkdir(parents=True)
    (d / "memory" / "u" / "a" / "x.md").write_text("hi")
    out = ops.backup(d, tmp_path / "bk")
    with tarfile.open(out) as t:
        assert "memory/u/a/x.md" in t.getnames()
