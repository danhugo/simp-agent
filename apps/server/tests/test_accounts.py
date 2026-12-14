import base64
import json
import urllib.parse

import httpx
from simp_agent.testing import FakeProvider

from simp_server.server import create_app, load_settings
from simp_server.store import SqliteStore


async def accounts_app(tmp_path, extra=""):
    (tmp_path / "settings.toml").write_text('allowed_emails = ["ann@gmail.com"]\nweb_url = "http://web/"\n' + extra +
                                            '[profiles.test]\napi = "fake"\nmodel = "m"\n')
    (tmp_path / ".env").write_text("GOOGLE_CLIENT_ID=cid\nGOOGLE_CLIENT_SECRET=csecret\n")
    app = create_app(load_settings(tmp_path), FakeProvider())
    mgr = app.state.mgr
    await mgr.store.open()
    return app, mgr


def client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost")


async def google_signin(c, mgr, email, verified=True):
    """Start -> fake Google -> callback; returns the callback response."""
    tok = base64.urlsafe_b64encode(json.dumps({"email": email, "email_verified": verified}).encode()).decode().rstrip("=")
    mgr.conns.http = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda req: httpx.Response(200, json={"access_token": "a", "id_token": f"h.{tok}.s"})))
    r = await c.get("/api/auth/google/start")
    assert r.status_code == 302
    q = urllib.parse.parse_qs(urllib.parse.urlparse(r.headers["location"]).query)
    assert q["redirect_uri"] == ["http://localhost:8766/api/auth/google/callback"]
    return await c.get("/api/auth/google/callback", params={"code": "x", "state": q["state"][0]})


def token_of(r) -> str:
    assert r.status_code == 302 and r.headers["location"].startswith("http://web/#login=")
    return r.headers["location"].split("#login=")[1]


async def test_google_allowed_email_signs_in(tmp_path):
    app, mgr = await accounts_app(tmp_path)
    try:
        async with client(app) as c:
            t = token_of(await google_signin(c, mgr, "Ann@Gmail.com"))
            h = {"Authorization": f"Bearer {t}"}
            assert (await c.get("/api/me", headers=h)).json() == {"name": "ann@gmail.com"}
            t2 = token_of(await google_signin(c, mgr, "ann@gmail.com"))  # same user, second device
            assert len(await mgr.store.list_users()) == 1
            assert (await c.post("/api/logout", headers=h)).status_code == 200
            assert (await c.get("/api/me", headers=h)).status_code == 401
            assert (await c.get("/api/me", headers={"Authorization": f"Bearer {t2}"})).status_code == 200
            await mgr.store.revoke("ann@gmail.com")
            assert (await google_signin(c, mgr, "ann@gmail.com")).status_code == 403
    finally:
        await mgr.store.close()


async def test_google_other_email_rejected(tmp_path):
    app, mgr = await accounts_app(tmp_path)
    try:
        async with client(app) as c:
            r = await google_signin(c, mgr, "eve@gmail.com")
            # no invite: back to the app's waitlist form, the email left in a short cookie to prefill it
            assert r.status_code == 302 and r.headers["location"].endswith("#waitlist")
            assert "simp_waitlist=eve%40gmail.com;" in r.headers["set-cookie"]
            assert await mgr.store.list_users() == []
    finally:
        await mgr.store.close()


async def test_google_unverified_email_rejected(tmp_path):
    app, mgr = await accounts_app(tmp_path)
    try:
        async with client(app) as c:
            assert (await google_signin(c, mgr, "ann@gmail.com", verified=False)).status_code == 403
            assert await mgr.store.list_users() == []
    finally:
        await mgr.store.close()


async def test_removed_email_loses_old_token(tmp_path):
    app, mgr = await accounts_app(tmp_path)
    try:
        async with client(app) as c:
            h = {"Authorization": f"Bearer {token_of(await google_signin(c, mgr, 'ann@gmail.com'))}"}
            cli = {"Authorization": f"Bearer {await mgr.store.add_user('bob')}"}  # CLI static token, no "@"
            assert (await c.get("/api/me", headers=h)).status_code == 200
            mgr.settings["allowed_emails"] = []
            assert (await c.get("/api/me", headers=h)).status_code == 401
            assert (await c.get("/api/me", headers=cli)).status_code == 200
    finally:
        await mgr.store.close()


async def test_google_login_matches_old_capital_name(tmp_path):
    app, mgr = await accounts_app(tmp_path)
    try:
        await mgr.store.add_user("Ann@gmail.com", token=False)  # older CLI-seeded name
        async with client(app) as c:
            token_of(await google_signin(c, mgr, "ann@gmail.com"))
            assert len(await mgr.store.list_users()) == 1
    finally:
        await mgr.store.close()


async def test_google_callback_needs_state_and_cookie(tmp_path):
    app, mgr = await accounts_app(tmp_path)
    try:
        async with client(app) as c:
            assert (await c.get("/api/auth/google/callback", params={"code": "x", "state": "forged"})).status_code == 400
            assert (await c.get("/api/auth/google/callback", params={"error": "access_denied"})).status_code == 400
    finally:
        await mgr.store.close()


async def test_password_endpoints_gone(tmp_path):
    app, mgr = await accounts_app(tmp_path)
    try:
        async with client(app) as c:
            for path in ("/api/login", "/api/signup"):
                assert (await c.post(path, json={"name": "ann", "password": "p"})).status_code in (404, 405)
            assert (await c.get("/api/signup-mode")).status_code in (404, 405)
    finally:
        await mgr.store.close()


async def test_static_token_revoke_rotate(tmp_path):
    app, mgr = await accounts_app(tmp_path)
    s = mgr.store
    try:
        t = await s.add_user("ann")
        async with client(app) as c:
            assert (await c.get("/api/sessions", headers={"Authorization": f"Bearer {t}"})).status_code == 200
            t2 = await s.rotate_token("ann")
            assert (await c.get("/api/sessions", headers={"Authorization": f"Bearer {t}"})).status_code == 401
            await s.revoke("ann")
            assert (await c.get("/api/sessions", headers={"Authorization": f"Bearer {t2}"})).status_code == 401
            assert not await s.user_active((await s.list_users())[0]["id"])
    finally:
        await s.close()


async def test_stage2_revoked_user_stays_revoked_after_upgrade(tmp_path):
    import sqlite3
    db = sqlite3.connect(tmp_path / "simp.db")
    db.execute("CREATE TABLE users(id TEXT PRIMARY KEY, name TEXT UNIQUE, token_sha256 TEXT UNIQUE)")
    db.execute("INSERT INTO users VALUES('1','alice','h1'), ('2','bob',NULL)")
    db.commit()
    db.close()
    s = SqliteStore({"data_dir": str(tmp_path)})
    await s.open()
    try:
        assert {u["name"]: u["active"] for u in await s.list_users()} == {"alice": 1, "bob": 0}
        assert await s.count_users() == 1
        assert await s.google_login("bob") is None  # revoked: no new token
    finally:
        await s.close()


async def test_me_returns_name(tmp_path):
    app, mgr = await accounts_app(tmp_path)
    try:
        t = await mgr.store.add_user("ann")
        async with client(app) as c:
            assert (await c.get("/api/me")).status_code == 401
            r = await c.get("/api/me", headers={"Authorization": f"Bearer {t}"})
            assert r.status_code == 200 and r.json() == {"name": "ann"}
    finally:
        await mgr.store.close()


async def test_models_maps_profile_to_model(tmp_path):
    app, mgr = await accounts_app(tmp_path)
    try:
        t = await mgr.store.add_user("ann")
        async with client(app) as c:
            assert (await c.get("/api/models")).status_code == 401
            r = await c.get("/api/models", headers={"Authorization": f"Bearer {t}"})
            assert r.status_code == 200 and r.json() == {"test": "m"}
    finally:
        await mgr.store.close()


async def test_delete_account_needs_typed_email_and_removes_everything(tmp_path):
    app, mgr = await accounts_app(tmp_path)
    try:
        async with client(app) as c:
            h = {"Authorization": f"Bearer {token_of(await google_signin(c, mgr, 'ann@gmail.com'))}"}
            uid = (await mgr.store.list_users())[0]["id"]
            await mgr.store.add_session(uid, "test")
            assert len(await mgr.store.list_sessions(uid)) == 1
            mem = mgr.mem_root / uid
            mem.mkdir(parents=True)
            (mem / "fact.md").write_text("x")
            bad = await c.post("/api/account/delete", headers=h, json={"confirm": "bob@gmail.com"})
            assert bad.status_code == 422
            assert (await c.get("/api/me", headers=h)).status_code == 200
            ok = await c.post("/api/account/delete", headers=h, json={"confirm": " Ann@Gmail.com "})
            assert ok.status_code == 200
            assert (await c.get("/api/me", headers=h)).status_code == 401
            assert await mgr.store.list_users() == []
            assert await mgr.store.list_sessions(uid) == []
            assert not mem.exists()
    finally:
        await mgr.store.close()


async def test_open_signup_caps_users_and_grants_starter_pack(tmp_path):
    app, mgr = await accounts_app(tmp_path, 'allow_local_sandbox = true\n[signup]\nopen = true\nmax_users = 2\npoints = 500\nquota_mb = 500\n')
    try:
        async with client(app) as c:
            assert (await c.get("/api/signup")).json() == {"open": True, "full": False, "max_users": 2}
            t = token_of(await google_signin(c, mgr, "bob@gmail.com"))  # not in allowed_emails
            h = {"Authorization": f"Bearer {t}"}
            assert (await c.get("/api/me", headers=h)).json() == {"name": "bob@gmail.com"}
            uid = next(u["id"] for u in await mgr.store.list_users() if u["name"] == "bob@gmail.com")
            assert (await mgr.store.credits(uid, 1000))["granted"] == 500
            assert (await mgr.store.ws_usage(uid))["quota_mb"] == 500
            token_of(await google_signin(c, mgr, "bob@gmail.com"))  # again: no second grant
            assert (await mgr.store.credits(uid, 1000))["granted"] == 500
            token_of(await google_signin(c, mgr, "cat@gmail.com"))  # seat 2 of 2
            assert (await c.get("/api/signup")).json() == {"open": False, "full": True, "max_users": 2}
            full = await google_signin(c, mgr, "dan@gmail.com")
            assert full.status_code == 302 and full.headers["location"].endswith("#waitlist")
            token_of(await google_signin(c, mgr, "ann@gmail.com"))  # invited still gets in when full
    finally:
        await mgr.store.close()


async def test_signup_closed_by_default(tmp_path):
    app, mgr = await accounts_app(tmp_path)
    try:
        async with client(app) as c:
            assert (await c.get("/api/signup")).json()["open"] is False
            r = await google_signin(c, mgr, "bob@gmail.com")
            assert r.headers["location"].endswith("#waitlist")
    finally:
        await mgr.store.close()


async def test_inactive_accounts_are_deleted_but_not_invited_or_active(tmp_path):
    import time
    from simp_server import accounts
    app, mgr = await accounts_app(tmp_path, 'allow_local_sandbox = true\n[signup]\nopen = true\ninactive_days = 15\n')
    try:
        async with client(app) as c:
            for e in ("ann@gmail.com", "bob@gmail.com", "cat@gmail.com"):  # ann is invited (allowed_emails)
                token_of(await google_signin(c, mgr, e))
        ids = {u["name"]: u["id"] for u in await mgr.store.list_users()}
        await mgr.store.add_session(ids["cat@gmail.com"], "test")  # cat is active later
        later = time.time() + 16 * 86400
        await mgr.store._do("UPDATE sessions SET updated=? WHERE user_id=?", later, ids["cat@gmail.com"])
        gone = await accounts.reap_inactive(mgr, now=later + 1)
        assert gone == [ids["bob@gmail.com"]]
        assert {u["name"] for u in await mgr.store.list_users()} == {"ann@gmail.com", "cat@gmail.com"}
        assert await accounts.reap_inactive(mgr, now=time.time()) == []  # nobody idle yet
    finally:
        await mgr.store.close()
