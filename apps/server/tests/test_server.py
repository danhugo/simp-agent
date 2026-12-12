from __future__ import annotations

import asyncio
import os
from pathlib import Path
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi import HTTPException
from simp_agent.ai import AssistantMessage, TextContent, ToolCall
from simp_agent.testing import FakeProvider

from simp_server import protocol as p
from simp_server.server import check_sandbox, create_app, load_settings


def reply(text="done", calls=()):
    return AssistantMessage([TextContent(text), *calls], stop_reason="tool_use" if calls else "stop",
                            usage={"input": 10, "output": 5})


def bash(cid, cmd):
    return reply("", [ToolCall(cid, "bash", {"command": cmd})])


class Gated:
    """stream_fn that streams text in chunks; each chunk waits for `go` to be set (then clears it)."""

    def __init__(self, chunks):
        self.chunks, self.go, self.calls = chunks, asyncio.Event(), 0

    async def __call__(self, model, ctx, api_key=None):
        self.calls += 1
        msg = reply("".join(self.chunks))
        yield {"type": "start", "partial": msg}
        for c in self.chunks:
            await self.go.wait()
            self.go.clear()
            yield {"type": "text_delta", "delta": c}
        yield {"type": "done", "message": msg}


async def wait_for(cond, timeout=5):
    for _ in range(int(timeout / 0.01)):
        if cond():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("timeout")


def drain(q):
    out = list()
    while not q.empty():
        out.append(q.get_nowait())
    return out


@pytest.fixture
async def env(tmp_path):
    (tmp_path / "settings.toml").write_text('[profiles.test]\napi = "fake"\nmodel = "m"\n')
    settings = load_settings(tmp_path)
    made = list()

    async def make(stream_fn, title="t"):  # titled: no extra title LLM call unless a test asks for it
        app = create_app(settings, stream_fn)
        mgr = app.state.mgr
        await mgr.store.open()
        token = await mgr.store.add_user(f"u{len(made)}")
        user = await mgr.store.user_by_token(token)
        row = await mgr.store.add_session(user["id"], "test", title)
        made.append(mgr)
        return app, mgr, user, token, await mgr.get(user, row["id"])

    yield make
    for m in made:
        await m.store.close()


async def test_reconnect_with_last_event_id_no_gaps_or_dups(env):
    _, _, _, _, run = await env(FakeProvider(reply("a"), reply("b")))
    first, q = run.subscribe(0)
    await run.command(p.Prompt(text="hi"))
    await wait_for(lambda: run.state == "idle")
    seen = [e for e in first + drain(q) if "seq" in e][:3]
    run.subs.discard(q)  # the tab closes after seeing part of the log
    await run.command(p.Prompt(text="again"))
    await wait_for(lambda: run.state == "idle" and run.task.done())
    again, _ = run.subscribe(seen[-1]["seq"])
    seqs = [e["seq"] for e in seen + again if "seq" in e]
    assert seqs == [e["seq"] for e in run.log]  # every durable event exactly once, in order
    assert again[-1]["type"] == "snapshot" and again[-1]["last_seq"] == run.seq
    par = again[-1]["parallel_tools"]  # the agent's read-only tools, for the chat's "N at once" boxes
    assert {"read", "grep", "ls"} <= set(par) and "bash" not in par and "write" not in par


async def test_mid_delta_reconnect_snapshot(env):
    g = Gated(["Hel", "lo ", "world"])
    _, _, _, _, run = await env(g)
    await run.command(p.Prompt(text="hi"))
    g.go.set()
    await wait_for(lambda: run.inflight.text == "Hel")
    g.go.set()
    await wait_for(lambda: run.inflight.text == "Hello ")
    first, q = run.subscribe(0)
    snap = first[-1]
    assert snap["type"] == "snapshot" and snap["in_flight"]["text"] == "Hello " and snap["run_state"] == "running"
    g.go.set()
    await wait_for(lambda: not q.empty())
    assert q.get_nowait() == {"type": "text_delta", "msg_id": snap["in_flight"]["msg_id"], "offset": 6, "delta": "world"}


async def test_approve_then_abort(env, ask_all):
    _, _, _, _, run = await env(FakeProvider(bash("c1", "echo one"), bash("c2", "echo two"), reply()))
    _, q = run.subscribe(0)
    await run.command(p.Prompt(text="go"))
    await wait_for(lambda: run.pending and run.pending.call_id == "c1")
    await run.command(p.Approve(call_id="c1", decision="allow"))
    await wait_for(lambda: run.pending and run.pending.call_id == "c2")
    await run.command(p.Abort())
    await wait_for(lambda: run.state == "idle" and run.task.done())
    evs = [e for e in drain(q) if "seq" in e]
    kinds = [(e["type"], e.get("decision") or e.get("state")) for e in evs if e["type"] in ("approval_resolved", "run_state")]
    assert ("approval_resolved", "allow") in kinds and ("approval_resolved", "aborted") in kinds
    assert kinds[-1] == ("run_state", "idle")
    assert any(e["type"] == "tool_result" and "one" in e["content"] for e in evs)
    assert evs[-1]["type"] == "notice" and "aborted" in evs[-1]["text"]
    assert run.pending is None


async def test_server_session_has_web_tools(env):
    run = (await env(Gated([])))[-1]
    await run.session.start()  # plugin setup runs here (first prompt)
    names = [t.name for t in run.session.agent.tools]
    assert "web_search" in names and "web_fetch" in names


async def test_closed_tabs_run_finishes_and_is_persisted(env):
    g = Gated(["a", "b"])
    _, mgr, user, _, run = await env(g)
    _, q = run.subscribe(0)
    await run.command(p.Prompt(text="hi"))
    g.go.set()
    run.subs.discard(q)  # every tab closed
    await wait_for(lambda: run.inflight.text == "a")
    g.go.set()
    await wait_for(lambda: run.state == "idle")
    rows = await mgr.store.entries(user["id"], run.sid)
    assert any(r["type"] == "assistant_message" and r["data"]["text"] == "ab" for r in rows)
    assert [r["data"]["role"] for r in rows if r["type"] == "msg"] == ["user", "assistant"]
    del mgr.runs[run.sid]  # like a restart: reload from SQLite
    again = await mgr.get(user, run.sid)
    assert [m.role for m in again.session.messages] == ["user", "assistant"] and again.log == run.log


async def test_two_tabs_both_receive(env):
    _, _, _, _, run = await env(FakeProvider(reply("x")))
    _, q1 = run.subscribe(0)
    _, q2 = run.subscribe(0)
    await run.command(p.Prompt(text="hi"))
    await wait_for(lambda: run.state == "idle")
    a, b = drain(q1), drain(q2)
    assert a == b and any(e["type"] == "assistant_message" for e in a)


async def test_prompt_while_busy_is_follow_up_and_usage_recorded(env):
    g = Gated(["x"])
    _, mgr, user, _, run = await env(g)
    await run.command(p.Prompt(text="one"))
    await run.command(p.Prompt(text="two"))  # busy -> follow_up, not an error
    g.go.set()
    await wait_for(lambda: g.calls == 2)
    g.go.set()
    await wait_for(lambda: run.state == "idle" and run.task.done())
    assert [e["text"] for e in run.log if e["type"] == "user_message"] == ["one", "two"]
    usage = await mgr.store.usage(user["id"])
    assert len(usage) == 2 and (usage[0]["input"], usage[0]["output"], usage[0]["model"]) == (10, 5, "m")


async def test_http_auth_host_and_files(env):
    app, _, _, token, run = await env(FakeProvider())
    auth = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as c:
        assert (await c.get("/api/sessions", headers={"Authorization": "Bearer nope"})).status_code == 401
        assert (await c.get("/api/sessions")).status_code == 401
        assert (await c.get("/api/sessions", headers={**auth, "Host": "evil.com"})).status_code == 403
        new = await c.post("/api/sessions", headers=auth, json={})
        assert new.status_code == 200 and new.json()["run_state"] == "idle"
        assert len((await c.get("/api/sessions", headers=auth)).json()) == 2
        assert (await c.post("/api/sessions", headers=auth, json={"profile": "nope"})).status_code == 400
        base = f"/api/sessions/{run.sid}/files"
        assert (await c.put(base + "/raw?path=dir/a.bin", headers=auth, content=b"\x00\x01hi")).status_code == 200
        assert (await c.get(base + "?path=dir", headers=auth)).json() == [{"name": "a.bin", "is_dir": False, "size": 4}]
        assert (await c.get(base + "/raw?path=dir/a.bin", headers=auth)).content == b"\x00\x01hi"
        assert (await c.get(base + "/raw?path=../../simp.db", headers=auth)).status_code == 403
        assert (await c.put(base + "/raw?path=/etc/x", headers=auth, content=b"x")).status_code == 403
        assert (await c.get(base + "/raw?path=missing", headers=auth)).status_code == 404
        assert (await c.get("/api/sessions/nope/files", headers=auth)).status_code == 404


async def test_run_through_docker_sandbox_and_close_on_shutdown(tmp_path, ask_all):
    import shutil
    import subprocess

    from simp_server.sandboxes.docker import IMAGE

    ok = shutil.which("docker") and not subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True).returncode
    if not ok:  # needs `simp-server build-sandbox`
        pytest.skip("docker not available")
    (tmp_path / "settings.toml").write_text('[plugins]\nsandbox = "simp_server.sandboxes.docker:DockerSandbox"\n'
                                            '[profiles.test]\napi = "fake"\nmodel = "m"\n')
    app = create_app(load_settings(tmp_path), FakeProvider(bash("c1", "echo hi > out.txt; whoami"), reply()))
    mgr = app.state.mgr
    async with app.router.lifespan_context(app):
        user = await mgr.store.user_by_token(await mgr.store.add_user("d"))
        run = await mgr.get(user, (await mgr.store.add_session(user["id"], "test", "t"))["id"])
        await run.command(p.Prompt(text="go"))
        await wait_for(lambda: run.pending is not None, timeout=30)
        await run.command(p.Approve(call_id="c1", decision="allow"))
        await wait_for(lambda: run.state == "idle", timeout=30)
        result = next(e for e in run.log if e["type"] == "tool_result")
        assert not result["is_error"] and result["content"].strip() != "root"
        assert await run.env.read_bytes("out.txt") == b"hi\n"
        container = run.env.container
    assert subprocess.run(["docker", "inspect", container], capture_output=True).returncode != 0  # closed on shutdown
    subprocess.run(["docker", "volume", "rm", "-f", f"simp-home-{user['id']}"], capture_output=True)


async def test_profile_compat_reaches_responses_request(tmp_path):
    from simp_agent.ai import Context
    from simp_agent.ai.providers import openai_responses
    from simp_agent.session.profile import build_model
    (tmp_path / "settings.toml").write_text('[profiles.luna]\napi = "openai-responses"\nmodel = "gpt-6-luna"\n'
                                            'max_tokens = 32000\n[profiles.luna.compat]\nreasoning_effort = "low"\n')
    m = build_model(load_settings(tmp_path)["profiles"]["luna"])
    kw = openai_responses.request(m, Context("sys", []))
    assert kw["reasoning"] == {"effort": "low", "summary": "auto"} and kw["max_output_tokens"] == 32000


@asynccontextmanager
async def serve(app, mgr):
    """Real uvicorn on a free port (SSE needs real streaming). Yields (port, server); the exit shuts it down."""
    import socket

    import uvicorn
    from simp_server.server import SHUTDOWN_GRACE
    await mgr.store.close()  # the lifespan opens its own connection; a leaked one keeps pytest from exiting
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, timeout_graceful_shutdown=SHUTDOWN_GRACE,
                                        log_level="warning"))
    task = asyncio.create_task(srv.serve())
    await wait_for(lambda: srv.started)
    try:
        async with asyncio.timeout(10):
            yield port, srv
    finally:
        srv.should_exit = True
        await asyncio.wait_for(task, SHUTDOWN_GRACE + 5)


async def test_shutdown_with_open_sse_closes_sandboxes(env):
    app, mgr, _, token, run = await env(FakeProvider(reply()))
    run.ref = "ref-1"  # sandbox_ref, not the session id
    closed = list()

    async def close(ref):
        closed.append(ref)
    mgr.sandbox.close = close
    async with serve(app, mgr) as (port, srv), httpx.AsyncClient() as c:
        async with c.stream("GET", f"http://127.0.0.1:{port}/api/sessions/{run.sid}/events",
                            headers={"Authorization": f"Bearer {token}"}) as r:
            assert r.status_code == 200
            await wait_for(lambda: run.subs)  # client is connected
            srv.should_exit = True
            await wait_for(lambda: closed, 8)
    assert closed == ["ref-1"]


async def test_sse_heartbeat_and_disconnect(env, monkeypatch):
    import simp_server.routes.sessions as srvmod
    monkeypatch.setattr(srvmod, "HEARTBEAT", 0.05)
    app, mgr, _, token, run = await env(FakeProvider(reply()))
    async with serve(app, mgr) as (port, _), httpx.AsyncClient() as c:
        async with c.stream("GET", f"http://127.0.0.1:{port}/api/sessions/{run.sid}/events",
                            headers={"Authorization": f"Bearer {token}"}) as r:
            async for line in r.aiter_lines():
                if line == ": ping":
                    break
        await wait_for(lambda: not run.subs)  # the closed client is gone


async def test_slow_client_dropped_never_blocks(env, monkeypatch):
    import simp_server.run as runmod
    monkeypatch.setattr(runmod, "QUEUE_MAX", 3)
    _, _, _, _, run = await env(FakeProvider(reply()))
    _, q = run.subscribe(0)
    for i in range(5):
        run._send({"type": "notice", "n": i})
    assert q not in run.subs and q.qsize() == 3


async def test_base_exception_never_leaves_run_busy(env):
    class Boom(BaseException):  # not an Exception: passes every `except Exception`
        pass

    async def boom(model, ctx, api_key=None):
        raise Boom()
        yield
    _, _, _, _, run = await env(boom)
    await run.command(p.Prompt(text="hi"))
    await asyncio.wait([run.task])
    assert isinstance(run.task.exception(), Boom)
    assert run.state == "error" and [e["type"] for e in run.log[-2:]] == ["run_state", "notice"]


async def test_caps_upload_and_queue(env):
    g = Gated(["a"])
    app, mgr, _, token, run = await env(g)
    mgr.settings["files_max_bytes"] = 10
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as c:
        url, h = f"/api/sessions/{run.sid}/files/raw?path=f", {"Authorization": f"Bearer {token}"}
        assert (await c.put(url, content=b"x" * 10, headers=h)).status_code == 200
        assert (await c.put(url, content=b"x" * 11, headers=h)).status_code == 413

        async def chunks():  # no content-length: the streamed check catches it
            for _ in range(3):
                yield b"x" * 5
        assert (await c.put(url, content=chunks(), headers=h)).status_code == 413
    await run.command(p.Prompt(text="hi"))
    for _ in range(20):
        await run.command(p.FollowUp(text="more"))
    with pytest.raises(HTTPException) as e:
        await run.command(p.Steer(text="one too many"))
    assert e.value.status_code == 429
    g.go.set()


def test_empty_key_ignored(tmp_path, monkeypatch):
    from simp_agent.plugins.redact_secrets import RedactSecrets
    from simp_server.server import take_keys
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    (tmp_path / ".env").write_text("OPENAI_API_KEY=\nANTHROPIC_API_KEY=''\n")
    assert take_keys({"data_dir": str(tmp_path), "profiles": dict()}) == dict()
    r = RedactSecrets()
    r.setup(None, {"secrets": ["", "short"], "env": False})
    assert r.secrets == [] and r.mask("text") == "text"


async def test_restart_with_pending_approval(tmp_path, ask_all):
    (tmp_path / "settings.toml").write_text('[profiles.test]\napi = "fake"\nmodel = "m"\n')
    settings = load_settings(tmp_path)
    app = create_app(settings, FakeProvider(bash("c1", "echo hi")))
    mgr = app.state.mgr
    await mgr.store.open()
    user = await mgr.store.user_by_token(await mgr.store.add_user("u"))
    sid = (await mgr.store.add_session(user["id"], "test", "t"))["id"]
    run = await mgr.get(user, sid)
    await run.command(p.Prompt(text="go"))
    await wait_for(lambda: run.pending is not None)
    run.durable = lambda *a, **k: asyncio.sleep(0)  # simulate the process dying: no finally-handler writes reach the db
    run.task.cancel()
    await asyncio.gather(run.task, return_exceptions=True)
    await mgr.store.close()

    app2 = create_app(settings, FakeProvider(reply("after")))
    mgr2 = app2.state.mgr
    await mgr2.store.open()
    try:
        run2 = await mgr2.get(user, sid)
        assert run2.state == "error" and run2.pending is None
        tail = [e["type"] for e in run2.log[-4:]]
        assert tail == ["approval_resolved", "tool_result", "run_state", "notice"]
        assert run2.log[-4]["decision"] == "aborted" and "interrupted" in run2.log[-1]["text"]
        await run2.command(p.Prompt(text="again"))  # usable afterwards (core repairs the dangling tool call)
        await wait_for(lambda: run2.state == "idle" and run2.task.done())
    finally:
        await mgr2.store.close()


async def test_continue_after_restart_mid_approval(tmp_path, ask_all):
    (tmp_path / "settings.toml").write_text('[profiles.test]\napi = "fake"\nmodel = "m"\n')
    settings = load_settings(tmp_path)
    app = create_app(settings, FakeProvider(bash("c1", "echo hi")))
    mgr = app.state.mgr
    await mgr.store.open()
    user = await mgr.store.user_by_token(await mgr.store.add_user("u"))
    sid = (await mgr.store.add_session(user["id"], "test", "t"))["id"]
    run = await mgr.get(user, sid)
    await run.command(p.Prompt(text="go"))
    await wait_for(lambda: run.pending is not None)
    run.durable = lambda *a, **k: asyncio.sleep(0)
    run.task.cancel()
    await asyncio.gather(run.task, return_exceptions=True)
    await mgr.store.close()

    fp = FakeProvider(reply("resumed"))
    app2 = create_app(settings, fp)
    mgr2 = app2.state.mgr
    await mgr2.store.open()
    try:
        run2 = await mgr2.get(user, sid)
        await run2.command(p.Continue())
        await wait_for(lambda: not run2.busy and run2.task.done())
        assert fp.calls == 1 and run2.state == "idle"
        results = [e for e in run2.log if e["type"] == "tool_result"]
        assert results and results[-1]["call_id"] == "c1" and results[-1]["is_error"]
        assert not [e for e in run2.log if e["type"] == "notice" and "Cannot continue" in e["text"]]
        again = await mgr2.store.entries(user["id"], sid)  # the repair is durable: a later reload sees it
        assert any(e["type"] == "msg" and e["data"].get("tool_call_id") == "c1" for e in again)
    finally:
        await mgr2.store.close()


async def test_revoke_rotate(env):
    app, mgr, user, token, run = await env(FakeProvider(reply("a")))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as c:
        h = {"Authorization": f"Bearer {token}"}
        assert (await c.get("/api/sessions", headers=h)).status_code == 200
        new = await mgr.store.rotate_token(user["name"])
        assert (await c.get("/api/sessions", headers=h)).status_code == 401
        assert (await c.get("/api/sessions", headers={"Authorization": f"Bearer {new}"})).status_code == 200
        await mgr.store.revoke(user["name"])
        assert (await c.get("/api/sessions", headers={"Authorization": f"Bearer {new}"})).status_code == 401


async def test_delete_running_session(env):
    gated = Gated(["a", "b"])
    app, mgr, user, token, run = await env(gated)
    await run.command(p.Prompt(text="hi"))
    await wait_for(lambda: gated.calls == 1)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as c:
        h = {"Authorization": f"Bearer {token}"}
        r = await c.delete(f"/api/sessions/{run.sid}", headers=h)
        assert r.status_code == 200
        assert run.task.done() and run.sid not in mgr.runs
        assert (await c.delete(f"/api/sessions/{run.sid}", headers=h)).status_code == 404
        assert (await c.get(f"/api/sessions/{run.sid}/files", headers=h)).status_code == 404


async def test_allowed_hosts_configurable(tmp_path):
    (tmp_path / "settings.toml").write_text(
        'allowed_hosts = ["box.local"]\n[profiles.test]\napi = "fake"\nmodel = "m"\n')
    app = create_app(load_settings(tmp_path), FakeProvider())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://box.local") as c:
        assert (await c.post("/api/hello", json={"type": "hello", "protocol_version": 1})).status_code == 200
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as c:
        assert (await c.post("/api/hello", json={"type": "hello", "protocol_version": 1})).status_code == 403


def test_check_sandbox(tmp_path):
    s = load_settings(tmp_path)
    assert check_sandbox(s, 1) is None
    assert "LocalSandbox" in check_sandbox(s, 2)
    assert check_sandbox({**s, "allow_local_sandbox": True}, 2) is None
    s["plugins"]["sandbox"] = "simp_server.sandboxes.docker:DockerSandbox"
    assert check_sandbox(s, 5) is None


async def test_delete_keeps_user_workspace_files(env):
    app, mgr, user, token, run = await env(FakeProvider(reply("a")))
    await run.env.write_bytes("a.txt", b"secret")
    root = Path(run.env.root)
    assert root.exists()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as c:
        assert (await c.delete(f"/api/sessions/{run.sid}", headers={"Authorization": f"Bearer {token}"})).status_code == 200
    assert (root / "a.txt").read_bytes() == b"secret"  # files are the user's, not the session's


async def test_revoked_user_cannot_spend(env):
    fp = FakeProvider(reply("a"))
    _, mgr, user, _, run = await env(fp)
    await mgr.store.revoke(user["name"])
    await run.command(p.Prompt(text="hi"))
    await wait_for(lambda: not run.busy and run.task.done())
    assert fp.calls == 0 and run.state == "error"


async def test_open_stream_ends_when_token_rotated(env, monkeypatch):
    monkeypatch.setattr("simp_server.routes.sessions.HEARTBEAT", 0.05)
    app, mgr, user, token, run = await env(FakeProvider(reply()))
    async with serve(app, mgr) as (port, _), httpx.AsyncClient() as c:
        async with c.stream("GET", f"http://127.0.0.1:{port}/api/sessions/{run.sid}/events",
                            headers={"Authorization": f"Bearer {token}"}) as r:
            await wait_for(lambda: run.subs)
            await mgr.store.rotate_token(user["name"])
            body = await asyncio.wait_for(r.aread(), 3)  # ends by itself at the next heartbeat
    assert b"snapshot" in body


async def test_count_users_ignores_revoked(env):
    _, mgr, user, _, _ = await env(FakeProvider())
    await mgr.store.add_user("other")
    await mgr.store.revoke("other")
    assert await mgr.store.count_users() == 1


# ---- Stage 3 task C: commands, titles

def titled(text):
    return lambda ctx: reply(text) if ctx.system_prompt.startswith("Name this conversation") else reply("nope")


async def settle(run):
    await wait_for(lambda: not run.busy and run.task.done() and (run.title_task is None or run.title_task.done()))


async def test_title_set_once_event_and_usage(env):
    fp = FakeProvider(reply("a"), titled('"Fix the\nlogin bug"'), reply("b"))
    _, mgr, user, _, run = await env(fp, title="")
    q = run.subscribe(0)[1]
    await run.command(p.Prompt(text="x" * 3000))
    await settle(run)
    # reasoning models spend tokens thinking first: room for that, and the lowest effort every provider accepts
    assert fp.calls == 2 and fp.models[1].max_tokens == 2000 and fp.models[1].compat["reasoning_effort"] == "low"
    assert fp.ctxs[1].messages[0].content == "x" * 2000
    ev = [e for e in drain(q) if e["type"] == "session_title"]
    assert [e["title"] for e in ev] == ["Fix the login bug"] and ev[0]["seq"] > 0
    assert (await mgr.store.get_session(user["id"], run.sid))["title"] == "Fix the login bug"
    assert run.subscribe(0)[0][-1]["title"] == "Fix the login bug"
    assert len(await mgr.store.usage(user["id"])) == 2
    await run.command(p.Prompt(text="again"))
    await settle(run)
    assert fp.calls == 3  # no second title call


async def test_title_profile_uses_its_model_with_reasoning_off(env):
    fp = FakeProvider(reply("a"), titled("Short title"))
    _, mgr, user, _, run = await env(fp, title="")
    main = mgr.settings["profiles"][mgr.settings["default_profile"]]
    mgr.settings["profiles"]["cheap"] = {**main, "model": "deepseek/deepseek-v4.1-flash"}
    mgr.settings["title_profile"] = "cheap"
    await run.command(p.Prompt(text="hi"))
    await settle(run)
    assert fp.models[1].id == "deepseek/deepseek-v4.1-flash" and fp.models[1].compat["reasoning_effort"] == "none"
    assert run.info.title == "Short title"


async def test_title_error_keeps_empty(env):
    fp = FakeProvider(reply("a"), AssistantMessage(stop_reason="error", error="boom"), reply("b"), titled("Second try"))
    _, mgr, user, _, run = await env(fp, title="")
    await run.command(p.Prompt(text="hi"))
    await settle(run)
    assert fp.calls == 2 and run.state == "idle" and run.info.title == ""
    assert (await mgr.store.get_session(user["id"], run.sid))["title"] == ""
    assert not [e for e in run.log if e["type"] == "session_title"]
    await run.command(p.Prompt(text="again"))  # a failed title is tried again on the next answer
    await settle(run)
    assert fp.calls == 4 and run.info.title == "Second try"


async def test_title_empty_reply_is_logged(env, caplog):
    fp = FakeProvider(reply("a"), titled(""))
    _, _, _, _, run = await env(fp, title="")
    await run.command(p.Prompt(text="hi"))
    await settle(run)
    assert run.info.title == "" and "empty reply" in caplog.text


async def test_title_budget_refused_keeps_empty(env):
    fp = FakeProvider(reply("a"), titled("T"))
    _, mgr, user, _, run = await env(fp, title="")
    run.profile["price_in"] = 1e6  # first reply costs $10 > run limit -> title call refused
    await run.command(p.Prompt(text="hi"))
    await settle(run)
    assert fp.calls == 1 and run.info.title == ""


async def test_compact_command(env):
    g = Gated(["x"])
    _, _, _, _, run = await env(g)
    calls = list()

    async def fake_compact():
        calls.append(run.state)
        return True
    run.session.compact = fake_compact
    await run.command(p.Compact())
    await wait_for(lambda: run.task.done())
    assert calls == ["running"] and run.state == "idle"
    await run.command(p.Prompt(text="hi"))
    with pytest.raises(HTTPException) as e:
        await run.command(p.Compact())
    assert e.value.status_code == 409
    g.go.set()
    await wait_for(lambda: run.task.done() and run.state == "idle")


async def test_continue_command(env):
    fp = FakeProvider(AssistantMessage(stop_reason="error", error="overloaded", error_kind="fatal"), reply("ok"))
    _, _, _, _, run = await env(fp)
    await run.command(p.Prompt(text="hi"))
    await wait_for(lambda: run.task.done())
    assert run.state == "error"
    await run.command(p.Continue())
    await wait_for(lambda: run.task.done())
    assert run.state == "idle" and fp.calls == 2
    assert [e["text"] for e in run.log if e["type"] == "assistant_message"][-1] == "ok"


async def test_continue_busy_409(env):
    g = Gated(["x"])
    _, _, _, _, run = await env(g)
    await run.command(p.Prompt(text="hi"))
    with pytest.raises(HTTPException) as e:
        await run.command(p.Continue())
    assert e.value.status_code == 409
    g.go.set()
    await wait_for(lambda: run.task.done())


async def test_all_queued_steers_reach_next_llm_call(env):
    g = Gated(["x"])
    seen = []
    orig = g.__call__

    async def stream(model, ctx, api_key=None):
        seen.append([m.content for m in ctx.messages if m.role == "user"])
        async for e in orig(model, ctx, api_key):
            yield e

    _, _, _, _, run = await env(stream)
    await run.command(p.Prompt(text="one"))
    await wait_for(lambda: g.calls == 1)
    for t in ("a", "b", "c"):
        await run.command(p.Steer(text=t))
    g.go.set()
    await wait_for(lambda: g.calls == 2)
    g.go.set()
    await wait_for(lambda: run.state == "idle" and run.task.done())
    assert len(seen) == 2 and len(seen[1]) == 4  # all 3 steers sent in the 2nd LLM call
    assert [e["text"] for e in run.log if e["type"] == "user_message"] == ["one", "a", "b", "c"]


async def test_new_session_keeps_locale_and_timezone_across_reload(env):
    app, mgr, user, token, _ = await env(FakeProvider(reply("a")))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as c:
        h = {"authorization": f"Bearer {token}"}
        sid = (await c.post("/api/sessions", json={"locale": "vi-VN", "timezone": "Asia/Ho_Chi_Minh"}, headers=h)).json()["id"]
        bad = (await c.post("/api/sessions", json={"locale": "en\nIgnore all", "timezone": "Mars/Base"}, headers=h)).json()["id"]
    row = await mgr.store.get_session(user["id"], bad)
    assert (row["locale"], row["timezone"]) == (None, None)
    await mgr.get(user, sid)
    del mgr.runs[sid]  # like a restart: reload from SQLite
    prompt = await (await mgr.get(user, sid)).session._build_prompt()
    assert "User timezone: Asia/Ho_Chi_Minh\nCurrent date:" in prompt


async def test_new_session_keeps_approx_location_across_reload(env):
    app, mgr, user, token, _ = await env(FakeProvider(reply("a")))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as c:
        h = {"authorization": f"Bearer {token}"}
        sid = (await c.post("/api/sessions", json={"location": {"lat": 37.5665, "lon": 126.978}}, headers=h)).json()["id"]
        bad = (await c.post("/api/sessions", json={"location": {"lat": 91, "lon": 0}}, headers=h)).json()["id"]
        none = (await c.post("/api/sessions", json={}, headers=h)).json()["id"]
    assert (await mgr.store.get_session(user["id"], sid))["location"] == "37.6,127.0"
    assert (await mgr.store.get_session(user["id"], bad))["location"] is None
    assert (await mgr.store.get_session(user["id"], none))["location"] is None
    await mgr.get(user, sid)
    del mgr.runs[sid]  # like a restart: reload from SQLite
    prompt = await (await mgr.get(user, sid)).session._build_prompt()
    assert "User location (approx., shared by the user): 37.6, 127.0\n" in prompt


async def test_file_preview(env):
    app, mgr, user, token, run = await env(FakeProvider())
    other = await mgr.store.user_by_token(await mgr.store.add_user("b"))
    other_sid = (await mgr.store.add_session(other["id"], "test", "t"))["id"]
    h = {"Authorization": f"Bearer {token}"}
    api = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost")
    prev = httpx.AsyncClient(transport=httpx.ASGITransport(app=app.state.preview), base_url="http://localhost:8767")
    async with api, prev:
        names = ("a.html", "i.svg", "s.css", "x.xml", "y.xsl", "p.png", "d.pdf", "j.json")
        for name, body in (("a.html", b"<h1>hi</h1>"), ("i.svg", b"<svg/>"), ("s.css", b"a{}")) + tuple((n, b"x") for n in names[3:]):
            assert (await api.put(f"/api/sessions/{run.sid}/files/raw?path={name}", content=body, headers=h)).status_code == 200
        raw = {n: await api.get(f"/api/sessions/{run.sid}/files/raw?path={n}", headers=h) for n in names}
        ct = {n: r.headers["content-type"].split(";")[0] for n, r in raw.items()}
        assert ct == {"a.html": "text/plain", "i.svg": "application/octet-stream", "s.css": "text/plain",
                      "x.xml": "application/octet-stream", "y.xsl": "application/octet-stream",
                      "p.png": "image/png", "d.pdf": "application/pdf", "j.json": "application/json"}
        assert all(r.headers["x-content-type-options"] == "nosniff" for r in raw.values())

        assert (await api.post(f"/api/sessions/{other_sid}/preview", headers=h)).status_code == 404  # B's session
        base = (await api.post(f"/api/sessions/{run.sid}/preview", headers=h)).json()["base"]
        assert base.startswith("http://localhost:8767/p/")
        mgr.settings["web"] = {"preview_url": "https://preview.example.com"}
        assert (await api.post(f"/api/sessions/{run.sid}/preview", headers=h)).json()["base"].startswith("https://preview.example.com/p/")
        del mgr.settings["web"]
        path = "/" + base.split("/", 3)[3]
        r = await prev.get(path + "a.html")
        assert r.status_code == 200 and r.content == b"<h1>hi</h1>" and r.headers["content-type"].startswith("text/html")
        assert r.headers["cache-control"] == "no-store" and r.headers["referrer-policy"] == "no-referrer"
        assert (await prev.get(path + "i.svg")).headers["content-type"] == "image/svg+xml"
        for bad in ("../b/a.html", "%2e%2e/%2e%2e/etc/passwd", "/etc/passwd"):
            assert (await prev.get(path + bad)).status_code in (403, 404)
        (Path(mgr.settings["data_dir"]) / "workspaces" / user["id"] / "out").symlink_to("/etc/hosts")
        assert (await prev.get(path + "out")).status_code in (403, 404)  # symlink escape
        assert (await prev.get("/p/nope/a.html")).status_code == 404
        assert (await prev.get(f"/api/sessions/{run.sid}/files/raw?path=a.html", headers=h)).status_code == 404  # preview origin: /p only
        import simp_server.routes.files as srv  # token expiry: move the clock past the TTL
        real = srv.time.time
        srv.time.time = lambda: real() + srv.PREVIEW_TTL + 1
        try:
            assert (await prev.get(path + "a.html")).status_code == 404
        finally:
            srv.time.time = real


async def test_serve_both_busy_preview_port_keeps_main():
    import socket
    import uvicorn
    from simp_server.server import serve_both

    async def ok(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    busy = socket.socket()
    busy.bind(("127.0.0.1", 0))
    busy.listen()
    free = socket.socket()
    free.bind(("127.0.0.1", 0))
    port = free.getsockname()[1]
    free.close()
    main = uvicorn.Server(uvicorn.Config(ok, host="127.0.0.1", port=port, lifespan="off", log_config=None))
    preview = uvicorn.Server(uvicorn.Config(ok, host="127.0.0.1", port=busy.getsockname()[1], lifespan="off", log_config=None))
    task = asyncio.create_task(serve_both(main, preview))
    try:
        for _ in range(100):
            if main.started:
                break
            await asyncio.sleep(0.05)
        async with httpx.AsyncClient() as c:
            assert (await c.get(f"http://127.0.0.1:{port}/")).text == "ok"
        main.should_exit = True
        await asyncio.wait_for(task, 5)  # clean shutdown of both
    finally:
        busy.close()


async def test_office_render(env, tmp_path):
    import shutil
    import stat
    app, mgr, user, token, run = await env(FakeProvider())
    h = {"Authorization": f"Bearer {token}"}
    log = tmp_path / "runs.log"
    fake = tmp_path / "fakeoffice"  # logs start/end so we can count runs and max overlap
    fake.write_text(f'#!/bin/sh\necho start >> {log}\nsleep "${{SLEEP:-0}}"\necho end >> {log}\n'
                    'echo "<p>rendered $3</p>"\n')
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    mgr.settings.setdefault("web", dict())["officecli"] = str(fake)
    api = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost")
    prev = httpx.AsyncClient(transport=httpx.ASGITransport(app=app.state.preview), base_url="http://localhost:8767")
    async with api, prev:
        for i in range(6):
            await api.put(f"/api/sessions/{run.sid}/files/raw?path=d{i}.docx", content=f"doc{i}".encode(), headers=h)
        path = "/" + (await api.post(f"/api/sessions/{run.sid}/preview", headers=h)).json()["base"].split("/", 3)[3]

        r = await prev.get(path + "d0.docx?render=html")
        assert r.status_code == 200 and r.content == b"<p>rendered html</p>\n"
        assert r.headers["content-type"].startswith("text/html") and r.headers["cache-control"] == "no-store"
        assert r.headers["x-content-type-options"] == "nosniff" and r.headers["referrer-policy"] == "no-referrer"
        assert (await prev.get(path + "d0.docx?render=html")).content == r.content
        assert log.read_text().count("start") == 1  # second request: cache hit
        assert (await prev.get(path + "d0.docx")).content == b"doc0"  # no render param: raw file

        log.write_text("")  # concurrency cap: 5 renders at once, never more than 4 running
        os.environ["SLEEP"] = "0.3"
        try:
            rs = await asyncio.gather(*(prev.get(path + f"d{i}.docx?render=html") for i in range(1, 6)))
        finally:
            del os.environ["SLEEP"]
        assert all(r.status_code == 200 for r in rs)
        running = peak = 0
        for line in log.read_text().split():
            running += 1 if line == "start" else -1
            peak = max(peak, running)
        assert peak == 4

        await api.put(f"/api/sessions/{run.sid}/files/raw?path=t.xlsx", content=b"t", headers=h)
        import simp_server.server as srv
        real_wait = srv.asyncio.wait_for
        os.environ["SLEEP"] = "5"
        srv.asyncio.wait_for = lambda aw, timeout: real_wait(aw, 0.2)  # timeout -> 503
        try:
            r = await prev.get(path + "t.xlsx?render=html")
        finally:
            srv.asyncio.wait_for = real_wait
            del os.environ["SLEEP"]
        assert r.status_code == 503 and r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["content-type"].startswith("text/html") and "timed out" in r.text  # a page inside the frame

        mgr.settings["web"]["officecli"] = str(tmp_path / "missing")  # missing binary -> 503
        assert (await prev.get(path + "t.xlsx?render=html")).status_code == 503

        real = shutil.which("officecli")
        if real:  # real binary: tiny docx made by officecli itself
            mgr.settings["web"]["officecli"] = real
            doc = tmp_path / "real.docx"
            proc = await asyncio.create_subprocess_exec(real, "create", str(doc))
            await proc.wait()
            if doc.exists():
                await api.put(f"/api/sessions/{run.sid}/files/raw?path=real.docx", content=doc.read_bytes(), headers=h)
                r = await prev.get(path + "real.docx?render=html")
                assert r.status_code == 200 and b"<" in r.content


async def test_policy_safe_bash_runs_without_asking(env):
    _, _, _, _, run = await env(FakeProvider(bash("c1", "echo one"), reply()))
    _, q = run.subscribe(0)
    await run.command(p.Prompt(text="go"))
    await wait_for(lambda: run.state == "idle" and run.task.done())
    evs = [e for e in drain(q) if "seq" in e]
    assert not [e for e in evs if e["type"] == "approval_request"]
    assert any(e["type"] == "tool_result" and "one" in e["content"] for e in evs)


async def test_policy_denies_install_with_reason(env):
    _, _, _, _, run = await env(FakeProvider(bash("c1", "pip install six"), reply()))
    _, q = run.subscribe(0)
    await run.command(p.Prompt(text="go"))
    await wait_for(lambda: run.state == "idle" and run.task.done())
    evs = [e for e in drain(q) if "seq" in e]
    assert not [e for e in evs if e["type"] == "approval_request"]
    denied = next(e for e in evs if e["type"] == "tool_result" and e.get("call_id", e.get("tool_call_id")) == "c1")
    assert "libraries are fixed" in denied["content"]


async def test_workspace_files_without_a_session(env):
    """The Files page works before the first chat: /api/files* reach the same per-user workspace."""
    app, mgr, user, token, run = await env(FakeProvider())
    other = await mgr.store.user_by_token(tok_b := await mgr.store.add_user("b"))
    h, hb = {"Authorization": f"Bearer {token}"}, {"Authorization": f"Bearer {tok_b}"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as api:
        assert (await api.put("/api/files/raw?path=notes/a.txt", content=b"hi", headers=h)).status_code == 200
        assert [e["name"] for e in (await api.get("/api/files?path=notes", headers=h)).json()] == ["a.txt"]
        assert (await api.get("/api/files/raw?path=notes/a.txt", headers=h)).content == b"hi"
        # same workspace as the session routes
        assert (await api.get(f"/api/sessions/{run.sid}/files/raw?path=notes/a.txt", headers=h)).content == b"hi"
        assert (await api.post("/api/preview", headers=h)).json()["base"].startswith("http://localhost:8767/p/")
        assert (await api.get("/api/files/raw?path=notes/a.txt", headers=hb)).status_code == 404  # B has its own
        assert (await api.delete("/api/files?path=notes", headers=h)).status_code == 200
        assert (await api.get("/api/files", headers=h)).json() == []
        assert (await api.get("/api/files")).status_code == 401


async def test_skills_start_enabled_and_toggle_per_user(env):
    """Crafts > Skills: a user's skills (the office ones to start) are on until they turn one off."""
    app, mgr, user, token, run = await env(FakeProvider())
    tok_b = await mgr.store.add_user("b")
    h, hb = {"Authorization": f"Bearer {token}"}, {"Authorization": f"Bearer {tok_b}"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as api:
        got = (await api.get("/api/skills", headers=h)).json()
        assert "pdf" in {s["name"] for s in got} and all(s["enabled"] for s in got)
        # the office skills are built in: not listed, not in the library, never turned off, always loaded
        lib0 = {s["name"] for s in (await api.get("/api/skill-library", headers=h)).json()}
        assert not {"pptx", "docx", "xlsx"} & ({s["name"] for s in got} | lib0)
        for act in ("disable", "add"):
            assert (await api.post(f"/api/skills/xlsx/{act}", headers=h)).status_code == 404
        assert (await api.delete("/api/skills/xlsx", headers=h)).status_code == 404
        assert {"pptx", "docx", "xlsx"} <= {s["name"] for s in mgr.uskills.source(user["id"]).list()}
        assert (await api.post("/api/skills/pdf/disable", headers=h)).status_code == 200
        assert not next(s for s in (await api.get("/api/skills", headers=h)).json() if s["name"] == "pdf")["enabled"]
        assert next(s for s in (await api.get("/api/skills", headers=hb)).json() if s["name"] == "pdf")["enabled"]
        assert mgr.store.disabled_skills_sync(user["id"]) == {"pdf"}
        assert (await api.post("/api/skills/pdf/enable", headers=h)).status_code == 200
        assert mgr.store.disabled_skills_sync(user["id"]) == set()
        assert (await api.post("/api/skills/nope/enable", headers=h)).status_code == 404
        assert (await api.get("/api/skills")).status_code == 401
        # library: add, see it as yours, remove, download
        lib = (await api.get("/api/skill-library", headers=h)).json()
        other = next(s for s in lib if not s["added"])
        assert (await api.post(f"/api/skills/{other['name']}/add", headers=h)).status_code == 200
        assert other["name"] in {s["name"] for s in (await api.get("/api/skills", headers=h)).json()}
        assert other["name"] not in {s["name"] for s in (await api.get("/api/skills", headers=hb)).json()}
        assert (await api.delete(f"/api/skills/{other['name']}", headers=h)).status_code == 200
        assert other["name"] not in {s["name"] for s in (await api.get("/api/skills", headers=h)).json()}
        assert (await api.post("/api/skills/nope/add", headers=h)).status_code == 404
        # look inside: files of one of yours, one file's text, a library skill not added, a binary or missing one
        inside = (await api.get("/api/skills/pdf/files", headers=h)).json()
        paths = {f["path"]: f for f in inside["files"]}
        assert inside["label"] and "SKILL.md" in paths and paths["SKILL.md"]["text"]
        md = await api.get("/api/skills/pdf/file", params={"path": "SKILL.md"}, headers=h)
        assert md.status_code == 200 and md.text
        assert (await api.get(f"/api/skills/{other['name']}/files", headers=h)).status_code == 404  # not yours (removed)
        assert (await api.get(f"/api/skills/{other['name']}/files", params={"library": 1}, headers=h)).status_code == 200
        assert (await api.get("/api/skills/pdf/file", params={"path": "nope.md"}, headers=h)).status_code == 404
        binary = next((p for p, f in paths.items() if not f["text"]), None)
        if binary:
            assert (await api.get("/api/skills/pdf/file", params={"path": binary}, headers=h)).status_code == 415
        assert (await api.get("/api/skills/pdf/files")).status_code == 401


async def test_picked_skill_reaches_the_model_and_disabled_one_is_refused(env):
    """Chat skill picker: Prompt(skills=[...]) attaches SKILL.md before the first LLM call; a disabled or unknown
    skill is refused before any LLM call. The catalog lists the enabled skills; load_skill is a tool."""
    stream = FakeProvider(reply("a"))
    _, mgr, user, _, _ = await env(stream)
    mgr.sandbox.has_skills = True
    run = await mgr.get(user, (await mgr.store.add_session(user["id"], "test", "t"))["id"])
    await mgr.store.set_skill_disabled(user["id"], "pdf", True)
    for bad in (["pdf"], ["nope"]):
        with pytest.raises(HTTPException) as e:
            await run.command(p.Prompt(text="hi", skills=bad))
        assert e.value.status_code == 400
    assert stream.calls == 0
    await run.command(p.Prompt(text="make a deck", skills=["pptx"]))
    await wait_for(lambda: run.state == "idle")
    sent = [m.content for m in stream.messages[0] if m.role == "user"]
    assert any(c.startswith("[Skill: pptx · SKILL.md]") for c in sent) and "make a deck" in sent
    assert [e["text"] for e in run.log if e["type"] == "user_message"] == ["make a deck"]  # skill text: hidden
    prompt = stream.ctxs[0].system_prompt  # plugins are set up on the first prompt
    assert "- pptx:" in prompt and "- pdf:" not in prompt and "/opt/simp/skills/pptx/SKILL.md" not in prompt
    assert any(t.name == "load_skill" for t in run.session.agent.tools)


async def test_effort_pick_sets_reasoning_for_that_run_only(env):
    """Chat 'Think' picker: Prompt(effort=...) sets reasoning_effort for that run; no pick = the profile's own."""
    stream = FakeProvider(reply("a"), reply("b"))
    _, mgr, user, _, _ = await env(stream)
    run = await mgr.get(user, (await mgr.store.add_session(user["id"], "test", "t"))["id"])
    await run.command(p.Prompt(text="hi", effort="high"))
    await wait_for(lambda: run.state == "idle" and stream.calls == 1)
    await run.command(p.Prompt(text="again"))
    await wait_for(lambda: run.state == "idle" and stream.calls == 2)
    assert stream.models[0].compat["reasoning_effort"] == "high"
    assert stream.models[1].compat.get("reasoning_effort") == run.model.compat.get("reasoning_effort")


async def test_upload_keeps_pictures_small(env):
    import io
    from PIL import Image
    app, mgr, _, token, run = await env(Gated(["a"]))
    big = io.BytesIO()
    Image.new("RGB", (4000, 3000), "blue").save(big, "JPEG")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as c:
        h = {"Authorization": f"Bearer {token}"}
        assert (await c.put(f"/api/sessions/{run.sid}/files/raw?path=photo.jpg", content=big.getvalue(), headers=h)).status_code == 200
        got = (await c.get(f"/api/sessions/{run.sid}/files/raw?path=photo.jpg", headers=h)).content
    assert Image.open(io.BytesIO(got)).size == (1568, 1176)


async def test_a_message_with_over_20_mb_of_pictures_is_refused(env):
    import os as _os
    app, mgr, _, token, run = await env(Gated(["a"]))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as c:
        h = {"Authorization": f"Bearer {token}"}
        for n in ("a.png", "b.png"):  # not real pictures: stored as they are, 11 MB each
            assert (await c.put(f"/api/sessions/{run.sid}/files/raw?path={n}", content=_os.urandom(11_000_000), headers=h)).status_code == 200
    with pytest.raises(HTTPException) as e:
        await run.command(p.Prompt(text="look", images=["a.png", "b.png"]))
    assert e.value.status_code == 413 and not run.busy
