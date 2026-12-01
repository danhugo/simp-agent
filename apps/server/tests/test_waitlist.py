import httpx

from simp_server.server import create_app, load_settings


async def test_waitlist_join(tmp_path):
    (tmp_path / "settings.toml").write_text('[profiles.test]\napi = "fake"\nmodel = "m"\n')
    app = create_app(load_settings(tmp_path))
    store = app.state.mgr.store
    await store.open()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://localhost") as c:
            assert (await c.post("/api/waitlist", json={"email": "Ann@Example.com", "note": "decks"})).json() == {"ok": True}
            assert (await c.post("/api/waitlist", json={"email": "ann@example.com"})).status_code == 200  # twice: kept once
            assert (await c.post("/api/waitlist", json={"email": "not-an-email"})).status_code == 422
            assert (await c.post("/api/waitlist", json={"email": "x@y.co", "note": "n" * 501})).status_code == 422
            assert (await c.get("/api/admin/waitlist")).status_code == 401  # admins only
        rows = await store.list_waitlist()
        assert [(r["email"], r["note"]) for r in rows] == [("ann@example.com", "decks")]
        store.WAITLIST_MAX = 1
        assert not await store.join_waitlist("bob@example.com")
    finally:
        await store.close()
