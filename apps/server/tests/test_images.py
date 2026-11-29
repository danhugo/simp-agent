"""/api/image: serves only picture links this server signed, fetched on demand (nothing kept)."""
from simp_server import web_tools
from simp_server.preview import image_link

from .test_accounts import accounts_app, client


async def test_image_proxy_only_signed_links(tmp_path, monkeypatch):
    app, mgr = await accounts_app(tmp_path)
    bodies = {"https://p/a.jpg": ("image/jpeg", b"JPEG"), "https://p/x.svg": ("image/svg+xml", b"<svg/>"),
              "https://p/big.jpg": ("image/jpeg", b"x" * 9_000_000)}
    monkeypatch.setattr(web_tools, "http_get", lambda u, max_bytes: (u, *bodies[u]))
    async with client(app) as c:
        ok = await c.get(image_link(mgr.image_key, "https://p/a.jpg"))
        assert ok.status_code == 200 and ok.content == b"JPEG" and ok.headers["content-type"] == "image/jpeg"
        assert (await c.get("/api/image", params={"u": "https://p/a.jpg", "s": "0" * 32})).status_code == 404
        assert (await c.get("/api/image", params={"u": "https://evil/?d=secret"})).status_code == 404
        assert (await c.get(image_link(mgr.image_key, "https://p/x.svg"))).status_code == 415
        assert (await c.get(image_link(mgr.image_key, "https://p/big.jpg"))).status_code == 413  # never half a picture
    await mgr.store.close()


def test_shrink_picture():
    import io
    from PIL import Image
    from simp_server.preview import shrink_picture
    buf = io.BytesIO()
    Image.new("RGB", (2000, 1000), "red").save(buf, "PNG")
    small, ctype = shrink_picture(buf.getvalue(), "image/png", 400)
    assert ctype == "image/jpeg" and Image.open(io.BytesIO(small)).size == (400, 200)
    assert shrink_picture(b"JPEG", "image/jpeg", 400) == (b"JPEG", "image/jpeg")  # unreadable: as is  # an open aiosqlite thread keeps the test process from exiting


def test_cell_prop():
    from simp_server.preview import cell_prop
    assert cell_prop("") == {"value": ""}
    assert cell_prop("=SUM(B2:B9)") == {"formula": "SUM(B2:B9)"}
    assert cell_prop("120,000,000") == {"value": "120000000"}
    assert cell_prop("-1,234.5") == {"value": "-1234.5"}
    assert cell_prop("Tháng 1, 2") == {"value": "Tháng 1, 2"}
    assert cell_prop("42") == {"value": "42"}


async def test_user_edits_reach_the_agent_once():
    from simp_server.preview import UserEdits
    u = UserEdits()
    assert await u.before_agent_start({}) == {}
    u.notes.append("a.xlsx Sheet1!B3 set to '5'")
    msg = (await u.before_agent_start({}))["messages"][0]
    assert "Sheet1!B3" in msg.content and msg.meta
    assert await u.before_agent_start({}) == {}  # told once


def test_edit_script_carries_the_page_nonce():
    from simp_server.preview import cells_of, with_edit_script
    page = (b'<html><head><meta http-equiv="Content-Security-Policy" content="script-src \'nonce-abc123\' '
            b'\'strict-dynamic\'"></head><body><table></table></body></html>')
    out = with_edit_script(page, {"S!A1": {"t": "String", "v": "</script><b>"}})
    assert b'<script nonce="abc123">' in out and b"/x/xlsx-editor.js?v=" in out
    assert b'id="simp-cells"' in out and b"</script><b>" not in out  # data can't close its tag
    assert out.index(b"simp-cells") < out.index(b"</body>")
    q = {"data": {"results": [
        {"path": "/S/D4", "format": {"type": "Number", "formula": "B4-C4", "cachedValue": "5", "numberformat": "#,##0"}},
        {"path": "/S/A1", "text": "Hi", "format": {"type": "String", "value": "Hi"}},
        {"path": "/S/B9", "format": {"type": "Number", "empty": True}}]}}
    assert cells_of(q) == {"S!D4": {"t": "Number", "f": "B4-C4", "v": "5", "nf": "#,##0"},
                           "S!A1": {"t": "String", "v": "Hi"}}


def test_edit_op():
    from simp_server.protocol import CellEdit
    from simp_server.preview import edit_op
    assert edit_op(CellEdit(cell="/S/B3", text="=A1*2")) == {"command": "set", "path": "/S/B3", "props": {"formula": "A1*2"}}
    assert edit_op(CellEdit(cell="/S/col[C]", width="96pt")) == {"command": "set", "path": "/S/col[C]", "props": {"width": "96pt"}}
    assert edit_op(CellEdit(cell="/S/row[5]", height="30.5pt"))["props"] == {"height": "30.5pt"}
    assert edit_op(CellEdit(cell="/S/col[C]", width="96; rm")) is None
    assert edit_op(CellEdit(cell="/S/../x", text="1")) is None


def test_history_pages_start_at_user_turns():
    from types import SimpleNamespace
    from simp_server.run import Run
    log = [{"seq": i, "type": "user_message" if i % 3 == 1 else "assistant_message"} for i in range(1, 10)]  # turns at 1,4,7
    r = SimpleNamespace(log=log, page_start=lambda b, t: Run.page_start(r, b, t))
    assert Run.page_start(r, 10, 1) == 7 and Run.page_start(r, 10, 2) == 4 and Run.page_start(r, 10, 3) == 0
    events, first = Run.history(r, 7, 1)
    assert first == 4 and [e["seq"] for e in events] == [4, 5, 6]
