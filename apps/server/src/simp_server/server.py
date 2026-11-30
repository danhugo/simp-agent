"""Real server: same HTTP API as fake.py, backed by AgentSession + SQLite. Plugin slots come from settings.toml.

GET/POST /api/sessions, GET /api/sessions/{id}/events (SSE), POST /api/sessions/{id}/commands,
GET /api/sessions/{id}/files?path=, GET|PUT /api/sessions/{id}/files/raw?path=   (all need Authorization: Bearer)
"""

from __future__ import annotations

import asyncio
import contextlib
import sys
import logging
import os
import time
import tomllib
from contextlib import asynccontextmanager
from importlib import import_module
from pathlib import Path
from typing import Protocol

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from simp_agent import ai
from simp_agent.agent.env import ExecutionEnv, LocalEnv
from simp_agent.plugins import build_plugins
from simp_server.sandboxes import user_root

from . import admin, budget, health, ops, workspace
from . import routes_apps, routes_auth, routes_files, routes_memory, routes_persona, routes_sessions, routes_skills
from .quota import Quota
from .user_skills import UserSkills
from .connections import providers
from .prompts import SHUTDOWN_GRACE
from .run import SessionManager, core_plugins

log = logging.getLogger("simp_server")

HOME = Path(os.environ.get("SIMP_SERVER_HOME", Path.home() / ".simp-server"))
SANDBOX_KINDS = {"docker": "simp_server.sandboxes.docker:DockerSandbox", "e2b": "simp_server.sandboxes.e2b:E2BSandbox"}
DEFAULT_PLUGINS = {"sandbox": "simp_server.server:LocalSandbox", "store": "simp_server.store:SqliteStore",
                   "auth": "simp_server.server:StaticTokenAuth"}


# ---- plugin slots ---------------------------------------------------------------------------------------------------

class Sandbox(Protocol):
    async def open(self, session_id: str, user_id: str) -> ExecutionEnv: ...  # rooted at the user's workspace

    async def close(self, session_id: str) -> None: ...  # never deletes files: they belong to the user


class Store(Protocol):  # see store.SqliteStore for the full method list
    async def open(self) -> None: ...


class Auth(Protocol):
    async def authenticate(self, request: Request) -> dict | None: ...  # user {id, name} or None


class LocalSandbox:
    """A per-user dir under the data dir; LocalEnv rooted there. Not isolation: DockerSandbox replaces it."""

    def __init__(self, settings: dict):
        self.root = Path(settings["data_dir"]) / "workspaces"

    async def open(self, session_id: str, user_id: str) -> LocalEnv:
        return LocalEnv(str(user_root(self.root, self.root.parent / "sandboxes", user_id, session_id).resolve()))

    async def close(self, session_id: str) -> None:
        pass


class StaticTokenAuth:
    def __init__(self, store):
        self.store = store

    async def authenticate(self, request: Request) -> dict | None:
        h = request.headers.get("authorization", "")
        return await self.store.user_by_token(h[7:]) if h.startswith("Bearer ") else None


def load_plugin(path: str):
    mod, _, name = path.partition(":")
    return getattr(import_module(mod), name)


def check_sandbox(settings: dict, n_users: int) -> str | None:
    """LocalSandbox runs tools on this machine as the server user: fine for one person, not for several."""
    if settings["plugins"]["sandbox"].endswith(":LocalSandbox") and n_users > 1 and not settings.get("allow_local_sandbox"):
        return (f"{n_users} users but the sandbox is LocalSandbox (no isolation). Run `simp-server build-sandbox` and set "
                "[plugins] sandbox = \"simp_server.sandboxes.docker:DockerSandbox\" (or SIMP_SANDBOX=docker), "
                "or set allow_local_sandbox = true.")
    return None


# ---- settings + keys ------------------------------------------------------------------------------------------------

def load_settings(home: Path = HOME) -> dict:
    f = home / "settings.toml"
    s = tomllib.loads(f.read_text()) if f.exists() else dict()
    s.setdefault("data_dir", str(home))
    s["data_dir"] = str(Path(s["data_dir"]).expanduser())
    kind = os.environ.get("SIMP_SANDBOX") or s.get("sandbox", dict()).get("kind")  # [sandbox] kind = "docker" | "e2b"
    docker = {"sandbox": SANDBOX_KINDS[kind]} if kind in SANDBOX_KINDS else {}
    s["plugins"] = {**DEFAULT_PLUGINS, **docker, **s.get("plugins", dict())}
    s.setdefault("profiles", dict())
    s.setdefault("host", "127.0.0.1")
    s["allowed_hosts"] = set(s.get("allowed_hosts", ["localhost", "127.0.0.1"]))
    s.setdefault("default_profile", next(iter(s["profiles"]), None))
    return s


def take_keys(settings: dict) -> dict:
    """Model keys from <data_dir>/.env and the process env. Removed from os.environ so sandboxed commands never see them."""
    names = ({pr.get("api_key_env") for pr in settings["profiles"].values()} | {"OPENAI_API_KEY", "ANTHROPIC_API_KEY",
             "SIMP_SECRET_KEY", "E2B_API_KEY", "TAVILY_API_KEY", "ADMIN_EMAILS"} | {settings.get("workspace", dict()).get(k, d) for k, d in (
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


# ---- app ------------------------------------------------------------------------------------------------------------


def create_app(settings: dict, stream_fn=ai.stream) -> FastAPI:
    pl = settings["plugins"]
    if err := workspace.check_config(settings):
        raise SystemExit(err)
    for pr in settings["profiles"].values():
        build_plugins(core_plugins(pr))  # a typo fails at boot, not on first chat
    store = load_plugin(pl["store"])(settings)
    sandbox = load_plugin(pl["sandbox"])(settings)
    auth = load_plugin(pl["auth"])(store)

    async def authed(request: Request) -> dict | None:
        """auth plus allowed_emails on every request: Google users (name has "@") lose access once removed."""
        u = await auth.authenticate(request)
        if u and "@" in u["name"] and u["name"].lower() not in {e.lower() for e in settings.get("allowed_emails", [])}:
            return None
        return u
    mgr = SessionManager(settings, store, sandbox, stream_fn)
    files = workspace.make_store(settings, mgr.keys)  # the Files panel's view of /work: never wakes a sandbox
    mgr.uskills = UserSkills(files, disk=Path(settings["data_dir"]) / "skills")  # in R2; v0.15.x disk copies move over
    if hasattr(sandbox, "skills"):
        sandbox.skills = mgr.uskills  # writes the user's skills into the sandbox before commands
    if hasattr(sandbox, "push_skills"):
        mgr.uskills.push = sandbox.push_skills  # and at once into a running one when the user adds or updates one
    quota = mgr.quota = Quota(settings, files, store)  # mgr.quota: the admin user page shows usage
    if hasattr(sandbox, "compute"):
        sandbox.store, sandbox.compute.db = files, store
        if hasattr(sandbox, "quota"):
            sandbox.quota = quota
        sandbox.compute.billing = budget.billing(settings)
        sandbox.keys = mgr.keys

    @asynccontextmanager
    async def lifespan(app):
        await store.open()
        await admin.load_overrides(settings, mgr)
        if err := check_sandbox(settings, await store.count_users()):
            raise SystemExit(err)
        for name, pr in settings["profiles"].items():
            if "price_in" not in pr or "price_out" not in pr:
                log.warning("profile %s has no prices: its calls cost $0 and never hit a budget", name)
        if hasattr(sandbox, "start"):  # e2b: adopt or kill sandboxes left by a previous server process
            await sandbox.start()
        evictor = asyncio.create_task(mgr.evict_loop(settings.get("evict_every", 60)))
        yield
        evictor.cancel()
        for run in list(mgr.runs.values()):
            await mgr.close_run(run)
        if hasattr(sandbox, "close_all"):
            await sandbox.close_all()
        mgr.mem_log.close()
        await store.close()

    app = FastAPI(lifespan=lifespan)
    app.state.mgr = mgr

    @app.middleware("http")
    async def host_guard(request: Request, call_next):  # DNS rebinding: only our own host names
        host = request.headers.get("host", "").rsplit(":", 1)[0]
        if host not in settings["allowed_hosts"]:
            return JSONResponse({"detail": "bad host"}, status_code=403)
        return await call_next(request)

    async def user(request: Request) -> dict:
        u = await authed(request)
        if u is None:
            raise HTTPException(401, "bad token")
        return u

    ready = health.Ready(health.checks(settings, store, files, sandbox, mgr.keys))

    routes_auth.mount(app, settings, mgr, store, user, ready, check_sandbox)
    admin.mount(app, settings, mgr, user)
    routes_memory.mount(app, settings, mgr, store, user)
    routes_persona.mount(app, settings, mgr, store, user)
    routes_sessions.mount(app, settings, mgr, store, user, authed)
    routes_apps.mount(app, settings, mgr, store, user)
    routes_skills.mount(app, mgr, store, user)
    routes_files.mount(app, settings, mgr, user, files, quota, sandbox)

    return app


async def with_store(fn):
    settings = load_settings()
    store = load_plugin(settings["plugins"]["store"])(settings)
    await store.open()
    try:
        return await fn(store)
    finally:
        await store.close()


async def user_id_of(who: str) -> str:
    users = await with_store(lambda s: s.list_users())
    return next((u["id"] for u in users if who in (u["id"], u["name"])), who)


async def sandboxes_cli(a) -> None:
    settings = load_settings()
    sandbox = load_plugin(settings["plugins"]["sandbox"])(settings)
    if not hasattr(sandbox, "list_all"):
        raise SystemExit("the sandbox is LocalSandbox: there are no sandboxes to list")
    sandbox.keys = take_keys(settings)
    if a.kill:
        print(f"killed {await sandbox.admin_kill(await user_id_of(a.kill))}")
    elif a.pause_all:
        print(f"paused {await sandbox.admin_pause_all()}")
    else:
        names = {u["id"]: u["name"] for u in await with_store(lambda s: s.list_users())}
        now = time.time()
        for r in await sandbox.list_all():
            age = int(now - r["started_at"].timestamp())
            print(f"{names.get(r['user_id'], r['user_id'])}\t{r['state']}\t{age // 3600}h{age % 3600 // 60:02d}m\t{r['id']}")


async def credit_cli(a) -> None:
    rate = budget.billing(load_settings())[1]

    async def run(s):
        if a.credit == "list":
            for u in await s.list_users():
                print(f"{u['name']}\t{(await s.credits(u['id'], rate))['balance']}")
            return
        uid = next((u["id"] for u in await s.list_users() if u["name"] == a.email.lower()), None)
        if uid is None:
            raise SystemExit(f"no user with email {a.email}")
        if a.credit == "add":
            await s.add_credit(uid, a.points, a.note)
        c = await s.credits(uid, rate)
        print(f"granted {c['granted']}\tspent {c['spent']}\tbalance {c['balance']}")

    await with_store(run)


async def restore_cli(a) -> None:
    from datetime import datetime
    settings = load_settings()
    at = datetime.fromisoformat(a.at)
    at = at if at.tzinfo else at.astimezone()
    store = workspace.make_store(settings, take_keys(settings))
    for key in await store.restore(await user_id_of(a.user), at, a.path):
        print("restored", key)


async def serve_both(main, preview) -> None:
    """Main server owns signals; preview follows it down. A preview bind failure only logs."""
    preview.capture_signals = contextlib.nullcontext

    async def run_preview():
        try:
            await preview.serve()
        except SystemExit:  # uvicorn exits on bind error
            log.warning("preview server failed to start (port %s busy?); previews unavailable", preview.config.port)

    task = asyncio.create_task(run_preview())
    try:
        await main.serve()
    finally:
        preview.should_exit = True
        await task


def main() -> None:
    import argparse

    import uvicorn

    ap = argparse.ArgumentParser(prog="simp-server")
    sub = ap.add_subparsers(dest="mode", required=True)
    sd = sub.add_parser("seed", help="create a user, print its token once")
    sd.add_argument("--name", required=True)
    sub.add_parser("users", help="list users")
    sub.add_parser("revoke", help="disable a user's token").add_argument("--name", required=True)
    sub.add_parser("rotate", help="new token for a user, print it once").add_argument("--name", required=True)
    r = sub.add_parser("run", help="real server on settings host (default 127.0.0.1)")
    r.add_argument("--port", type=int, default=8766)
    r.add_argument("--fake-llm", action="store_true", help="deterministic scripted model (e2e)")
    b = sub.add_parser("backup", help="snapshot the data dir into a .tar.gz")
    b.add_argument("--to", required=True)
    b.add_argument("--keep", type=int, default=0, help="keep only the newest N backups in --to (0 = keep all)")
    sub.add_parser("pause", help="kill switch: refuse every LLM call until resume")
    sub.add_parser("resume", help="lift the kill switch")
    sx = sub.add_parser("sandboxes", help="list user sandboxes (user, age, state); --kill USER, --pause-all")
    sx.add_argument("--kill", metavar="USER", help="kill a user's sandbox (name or id); files stay")
    sx.add_argument("--pause-all", action="store_true", help="pause every running sandbox (docker: stop)")
    wr = sub.add_parser("workspace-restore", help="restore a user's workspace files to a past time (s3 store, versioned)")
    wr.add_argument("--user", required=True, help="name or id")
    wr.add_argument("--at", required=True, help="ISO time, e.g. 2026-11-16T09:30:00+09:00 (no zone = local)")
    wr.add_argument("--path", default="", help="only this file or dir")
    cr = sub.add_parser("credit", help="billing points: add, show, list").add_subparsers(dest="credit", required=True)
    ca = cr.add_parser("add", help="grant points (negative to correct)")
    ca.add_argument("--email", required=True)
    ca.add_argument("--points", type=int, required=True)
    ca.add_argument("--note", default="")
    cr.add_parser("show", help="granted, spent, balance").add_argument("--email", required=True)
    cr.add_parser("list", help="every user's balance")
    a = ap.parse_args()
    if a.mode == "credit":
        return asyncio.run(credit_cli(a))
    if a.mode in ("pause", "resume"):
        f = Path(load_settings()["data_dir"]) / "PAUSED"
        f.touch() if a.mode == "pause" else f.unlink(missing_ok=True)
        print(a.mode + "d")
        return
    if a.mode == "sandboxes":
        return asyncio.run(sandboxes_cli(a))
    if a.mode == "workspace-restore":
        return asyncio.run(restore_cli(a))
    if a.mode == "backup":
        print(ops.backup(Path(load_settings()["data_dir"]), Path(a.to), keep=a.keep))
    elif a.mode == "seed":
        async def seed(s):
            token = await s.add_user(a.name)
            if err := check_sandbox(load_settings(), await s.count_users()):
                print(f"warning: {err} A running server keeps going; it refuses to start next time.", file=sys.stderr)
            return token
        print(asyncio.run(with_store(seed)))
    elif a.mode == "users":
        for u in asyncio.run(with_store(lambda s: s.list_users())):
            print(f"{u['name']}\t{'active' if u['active'] else 'revoked'}")
    elif a.mode == "revoke":
        if not asyncio.run(with_store(lambda s: s.revoke(a.name))):
            raise SystemExit(f"no active user named {a.name}")
        print("revoked")
    elif a.mode == "rotate":
        if (t := asyncio.run(with_store(lambda s: s.rotate_token(a.name)))) is None:
            raise SystemExit(f"no user named {a.name}")
        print(t)
    else:
        if a.fake_llm:
            from .fakellm import stream
        # open SSE streams never end on their own; without the timeout uvicorn waits forever and lifespan never closes sandboxes
        ops.setup_logging()
        settings = load_settings()
        ops.setup_sentry(settings["data_dir"])  # no-op without SENTRY_DSN
        app = create_app(settings, stream if a.fake_llm else ai.stream)
        main, preview = (uvicorn.Server(uvicorn.Config(x, host=settings["host"], port=port, log_config=None,
                                                       timeout_graceful_shutdown=SHUTDOWN_GRACE))
                         for x, port in ((app, a.port), (app.state.preview, settings.get("web", dict()).get("preview_port", 8767))))
        preview.config.lifespan = "off"
        asyncio.run(serve_both(main, preview))
