from __future__ import annotations

import asyncio
import json
import time
import tarfile

import aiosqlite
import httpx
from simp_agent.ai import AssistantMessage, TextContent, ToolCall
from simp_agent.testing import FakeProvider

from simp_server import protocol as p
from simp_server.dreamy import Dreamy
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


async def test_open_drops_old_memories_table(tmp_path):
    """A db from before the Markdown memory still has the memories table: open() must drop it, not fail."""
    async with aiosqlite.connect(tmp_path / "simp.db") as db:
        await db.executescript("CREATE TABLE memories(id TEXT PRIMARY KEY, content TEXT);"
                               "INSERT INTO memories VALUES('m1', 'old');")
    s = SqliteStore({"data_dir": str(tmp_path)})
    await s.open()
    assert not await s._all("SELECT name FROM sqlite_master WHERE name='memories'")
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


async def _api(tmp_path):
    app, mgr = await _app(tmp_path, FakeProvider())
    s = mgr.store
    ta, tb = await s.add_user("a"), await s.add_user("b")
    return app, mgr, {"authorization": f"Bearer {ta}"}, {"authorization": f"Bearer {tb}"}


def _client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost")


def _fact(name="tea", **kw):
    return {"name": name, "content": "likes tea", "description": "tea", "level": 3} | kw


async def test_memory_api_post_list_export(tmp_path):
    app, mgr, ha, hb = await _api(tmp_path)
    async with _client(app) as c:
        r = await c.post("/api/memories", json=_fact(content=f"likes tea {SECRET}"), headers=ha)
        assert r.json()["result"] == "written"
        assert (await c.post("/api/memories", json=_fact(), headers=ha)).json() == {"result": "updated", "name": "tea"}
        assert (await c.post("/api/memories", json=_fact("Bad Name"), headers=ha)).status_code == 400
        assert (await c.post("/api/memories", json=_fact("core"), headers=ha)).status_code == 400
        assert (await c.post("/api/memories", json=_fact(content="  "), headers=ha)).status_code == 400
        [f] = (await c.get("/api/memories", headers=ha)).json()
        assert f["name"] == "tea" and set(f) == {"name", "description", "level", "updated", "content", "provenance"}
        ex = await c.get("/api/memories/export", headers=ha)
        assert "attachment" in ex.headers["content-disposition"] and ex.json() == [f]
        assert (await c.get("/api/memories", headers=hb)).json() == []
    await _close(mgr)


async def test_memory_api_auto_name(tmp_path):
    app, mgr, ha, _ = await _api(tmp_path)
    async with _client(app) as c:
        new = {"content": "Gia đình: vợ là Sara", "level": 4}
        assert (await c.post("/api/memories", json=new, headers=ha)).json() == {"result": "written", "name": "gia-dinh-vo-la-sara"}
        assert (await c.post("/api/memories", json=new | {"content": "Gia đình: vợ là Sara!"}, headers=ha)).json()["name"] == "gia-dinh-vo-la-sara-2"
        assert (await c.post("/api/memories", json={"content": "x", "description": "Core"}, headers=ha)).json()["name"] == "core-2"
        facts = {f["name"]: f for f in (await c.get("/api/memories", headers=ha)).json()}
        assert facts["gia-dinh-vo-la-sara"]["content"] == "Gia đình: vợ là Sara"
        assert facts["gia-dinh-vo-la-sara"]["description"] == "Gia đình: vợ là Sara"
    await _close(mgr)


async def test_memory_api_patch_and_delete(tmp_path):
    app, mgr, ha, hb = await _api(tmp_path)
    async with _client(app) as c:
        await c.post("/api/memories", json=_fact(), headers=ha)
        assert (await c.patch("/api/memories/nope", json={"level": 4}, headers=ha)).status_code == 404
        assert (await c.patch("/api/memories/tea", json={"level": 4}, headers=hb)).status_code == 404
        assert (await c.patch("/api/memories/tea", json={"level": 4, "content": SECRET}, headers=ha)).status_code == 200
        [f] = (await c.get("/api/memories", headers=ha)).json()
        assert f["level"] == 4 and f["description"] == "tea" and f["content"] == "[REDACTED]"
        assert (await c.delete("/api/memories/tea", headers=hb)).status_code == 404
        assert (await c.delete("/api/memories/tea", headers=ha)).status_code == 200
        assert (await c.delete("/api/memories/tea", headers=ha)).status_code == 404
    await _close(mgr)


async def test_delete_all_leaves_no_files_and_one_dream_row_per_agent(tmp_path):
    app, mgr, ha, hb = await _api(tmp_path)
    s = mgr.store
    uid = (await s._all("SELECT id FROM users WHERE name='a'"))[0]["id"]
    bid = (await s._all("SELECT id FROM users WHERE name='b'"))[0]["id"]
    ag2 = await _second_agent(s, uid)
    async with _client(app) as c:
        await c.post("/api/memories", json=_fact(), headers=ha)
        await c.post(f"/api/memories?agent={ag2}", json=_fact(), headers=ha)
        await c.post("/api/memories", json=_fact(), headers=hb)
        assert (await c.delete("/api/memories", headers=ha)).status_code == 200
        assert (await c.get("/api/memories", headers=ha)).json() == []
        assert (await c.get(f"/api/memories?agent={ag2}", headers=ha)).json() == []
        assert len((await c.get("/api/memories", headers=hb)).json()) == 1
    assert not list((tmp_path / "memory" / uid).rglob("*.md")) and list((tmp_path / "memory" / bid).rglob("tea.md"))
    rows = mgr.mem_log._run("select agent_id, op, query from memory_log where user_id=?", (uid,))
    assert len(rows) == 2 and {r[0] for r in rows} == {await s.default_agent(uid), ag2}
    assert all(r[1] == "dream" and "learn only from new chats" in r[2] for r in rows)
    assert mgr.mem_log._run("select count(*) from memory_log where user_id=?", (bid,))[0][0] >= 1
    await _close(mgr)


async def _second_agent(s, uid):
    await s._do("INSERT INTO agents VALUES(?,?,?,?,?)", "ag2", uid, "second", "", 9e9)
    return "ag2"


async def test_agent_memory_isolated_in_rest_and_chat(tmp_path):
    fp = FakeProvider(reply())
    app, mgr, ha, hb = await _api(tmp_path)
    app.state.mgr.stream_fn = fp
    uid = (await mgr.store._all("SELECT id FROM users WHERE name='a'"))[0]["id"]
    ag2 = await _second_agent(mgr.store, uid)
    async with _client(app) as c:
        assert (await c.post(f"/api/memories?agent={ag2}", json=_fact("zebra-fact", description="zebra"), headers=ha)).status_code == 200
        assert (await c.get("/api/memories", headers=ha)).json() == []
        assert len((await c.get(f"/api/memories?agent={ag2}", headers=ha)).json()) == 1
    user = await mgr.store.user_by_token(ha["authorization"][7:])
    await _chat(mgr, user, "hi")
    assert "zebra" not in fp.ctxs[0].system_prompt
    await _close(mgr)


async def test_other_users_agent_404(tmp_path):
    app, mgr, ha, hb = await _api(tmp_path)
    b = (await mgr.store._all("SELECT id FROM users WHERE name='b'"))[0]["id"]
    bag = await mgr.store.default_agent(b)
    async with _client(app) as c:
        for r in (await c.get(f"/api/memories?agent={bag}", headers=ha), await c.get("/api/memories?agent=zzz", headers=ha),
                  await c.post(f"/api/memories?agent={bag}", json=_fact(), headers=ha)):
            assert r.status_code == 404
        for r in (await c.patch(f"/api/memories/tea?agent={bag}", json={"level": 2}, headers=ha),
                  await c.delete(f"/api/memories/tea?agent={bag}", headers=ha),
                  await c.get(f"/api/memories/export?agent={bag}", headers=ha)):
            assert r.status_code == 404
        assert (await c.get(f"/api/memories?agent={bag}", headers=hb)).status_code == 200
    await _close(mgr)


# dreamy

async def _setup(tmp_path, *replies, turns=3):
    fp = FakeProvider(*replies)
    app, mgr = await _app(tmp_path, fp)
    u = await mgr.store.user_by_token(await mgr.store.add_user("a"))
    row = await mgr.store.add_session(u["id"], "test", "t")
    seq = 0
    for i in range(turns):
        for typ, text in (("user_message", f"I have a dog named Bun {i}"), ("assistant_message", f"Nice, Bun {i}!")):
            seq += 1
            await mgr.store.add_entry(u["id"], row["id"], seq, typ, {"text": text})
    old = time.time() - 3 * 3600
    await mgr.store._do("UPDATE sessions SET updated=? WHERE id=?", old, row["id"])
    return fp, app, mgr, u, row


def _dreamed_earlier(mgr):  # move the dream before the chat: the chat looks new again
    mgr.mem_log._run("update memory_log set at=at-5*3600 where op='dream'")


def _results(msgs):
    return [m.content if isinstance(m.content, str) else getattr(m.content[0], "text", m.content[0])
            for m in msgs if m.role == "tool_result"]


def _call(name, args, i="c1"):
    return reply("", [ToolCall(i, name, args)])


def _w(name="dog", evidence="dog named Bun 2", **kw):
    return {"name": name, "content": "User has a dog named Bun.", "description": "dog Bun", "level": 3,
            "evidence": evidence} | kw


async def test_due_only_after_idle_and_new_activity(tmp_path):
    fp, app, mgr, u, row = await _setup(tmp_path, reply())
    d = Dreamy(mgr)
    [job] = await d.due()
    assert job.user_id == u["id"]
    assert not await d.due(now=time.time() - 3 * 3600 + 60)  # not idle long enough yet
    await d.run(job)
    assert not await d.due()  # nothing new since the dream
    _dreamed_earlier(mgr)
    assert len(await d.due()) == 1  # activity after the (now older) dream, and idle
    await _close(mgr)


async def test_writes_fact_with_evidence_refuses_without(tmp_path):
    fp, app, mgr, u, row = await _setup(
        tmp_path, _call("memory_write", _w("cat", evidence="I have a cat")), _call("memory_write", _w()), reply())
    d = Dreamy(mgr)
    [job] = await d.due()
    s = await d.run(job)
    assert s["chats"] == 1 and s["changed"] == 1
    results = _results(fp.messages[1])
    assert "refused" in results[0]
    f = (mgr.mem_root / u["id"] / job.agent_id / "dog.md").read_text()
    assert row["id"] in f  # provenance: the chat the quote came from
    assert not (mgr.mem_root / u["id"] / job.agent_id / "cat.md").exists()
    ev = mgr.mem_log._run("select by, query from memory_log where name='dog'")
    assert ev == [("dreamy", "dog named Bun 2")]
    # the next run reads only new messages: none, and no user action -> no LLM call
    calls = fp.calls
    _dreamed_earlier(mgr)
    [job] = await d.due()
    assert (await d.run(job))["chats"] == 0 and fp.calls == calls
    await _close(mgr)


async def test_core_checks(tmp_path):
    fp, app, mgr, u, row = await _setup(
        tmp_path, _call("memory_write", _w()),
        _call("core_write", {"text": "Loves dogs."}),  # no sources
        _call("core_write", {"text": "Loves dogs. ‹nope›"}),  # unknown source
        _call("core_write", {"text": "x" * 2100 + " ‹dog›"}),  # too long
        _call("core_write", {"text": "Has a dog, Bun. ‹dog›"}), reply())
    d = Dreamy(mgr)
    [job] = await d.due()
    await d.run(job)
    out = _results(fp.messages[-1])
    assert out[1].startswith("refused: no") and out[2].startswith("refused: unknown") and out[3].startswith("refused: 2")
    assert out[4] == "saved"
    core = (mgr.mem_root / u["id"] / job.agent_id / "CORE.md").read_text()
    assert core.startswith("Has a dog")
    await _close(mgr)


async def test_short_chats_skipped(tmp_path):
    fp, app, mgr, u, row = await _setup(tmp_path, turns=2)
    d = Dreamy(mgr)
    [job] = await d.due()
    assert (await d.run(job))["chats"] == 0 and fp.calls == 0
    await _close(mgr)


async def test_failed_run_writes_no_dream_row(tmp_path):
    from simp_agent.ai import AssistantMessage
    fp, app, mgr, u, row = await _setup(tmp_path, AssistantMessage(stop_reason="error", error="boom"))
    d = Dreamy(mgr)
    [job] = await d.due()
    try:
        await d.run(job)
        raise AssertionError("should raise")
    except RuntimeError:
        pass
    assert not mgr.mem_log._run("select 1 from memory_log where op='dream'")
    assert len(await d.due()) == 1  # tried again next time
    await _close(mgr)


async def test_delete_all_marks_old_chats_read(tmp_path):
    fp, app, mgr, u, row = await _setup(tmp_path)
    token = (await mgr.store._all("SELECT name FROM users WHERE id=?", u["id"]))[0]["name"]
    tok = await mgr.store.rotate_token(token)
    async with _client(app) as c:
        assert (await c.delete("/api/memories", headers={"authorization": f"Bearer {tok}"})).status_code == 200
    [(q,)] = mgr.mem_log._run("select query from memory_log where op='dream'")
    assert json.loads(q)["seen"] == {row["id"]: 6}
    d = Dreamy(mgr)
    assert not await d.due()  # the delete is the last "dream": nothing new since
    await _close(mgr)
