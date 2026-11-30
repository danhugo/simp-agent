"""Office/xlsx preview helpers and picture shrinking/signing."""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import re
import urllib.parse
from pathlib import Path

from simp_agent.ai import UserMessage


def shrink_picture(body: bytes, ctype: str, width: int) -> tuple[bytes, str]:
    """A copy at most `width` px wide, as JPEG (quality 82); the original when it is already small or unreadable."""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(body))
        if im.width <= width:
            return body, ctype
        im.thumbnail((width, width * 4))
        out = io.BytesIO()
        im.convert("RGB").save(out, "JPEG", quality=82, optimize=True)
        return out.getvalue(), "image/jpeg"
    except Exception:
        return body, ctype


# Spreadsheet previews edit in place: static/xlsx-editor.js (built from apps/web/xlsx-editor) is added to OfficeCLI's
# page with the workbook's cells as JSON. Edits stay in the page (formulas recalculate there) until the user saves.
XLSX_EDITOR = Path(__file__).parent / "static" / "xlsx-editor.js"
XLSX_EDIT_STYLE = (b"<style>td[data-path],th.col-header,th.row-header{cursor:cell;user-select:none}"
                   b"td.simp-range{background-image:linear-gradient(rgba(49,130,246,.12),rgba(49,130,246,.12))}"
                   b"td.simp-sel{outline:2px solid #3182F6;outline-offset:-2px}"
                   b"html.simp-col-resize,html.simp-col-resize *{cursor:col-resize!important}"
                   b"html.simp-row-resize,html.simp-row-resize *{cursor:row-resize!important}"
                   b"th.col-header.simp-edge{box-shadow:inset -3px 0 0 #3182F6}"
                   b"th.row-header.simp-edge{box-shadow:inset 0 -3px 0 #3182F6}"
                   b"td.simp-dirty{box-shadow:inset 0 0 0 9999px rgba(250,204,21,.22)}"
                   b".simp-cell-input{position:absolute;z-index:99;box-sizing:border-box;border:2px solid #3182F6;"
                   b"padding:1px 4px;font:inherit;font-size:11pt;background:#fff;color:#111;outline:none}</style>")


def with_edit_script(page: bytes, cells: dict) -> bytes:
    """The spreadsheet preview with the editor added: its cells as JSON, and a loader for static/xlsx-editor.js.
    OfficeCLI's page allows only scripts carrying its CSP nonce ('strict-dynamic'), so the loader carries the same one
    and the editor it inserts is then allowed too (the server's own script, on a page the server rendered)."""
    m = re.search(rb"'nonce-([A-Za-z0-9+/=_-]+)'", page)
    nonce = b' nonce="' + m.group(1) + b'"' if m else b""
    data = json.dumps({"cells": cells}, ensure_ascii=False).replace("</", "<\\/").encode()
    add = (XLSX_EDIT_STYLE + b'<script type="application/json" id="simp-cells">' + data + b"</script>"
           b"<script" + nonce + b'>(function(){var s=document.createElement("script");s.src="/x/xlsx-editor.js?v=' +
           hashlib.sha256(XLSX_EDITOR.read_bytes()).hexdigest()[:12].encode() + b'";'
           b"document.body.appendChild(s)})()</script>")
    return page.replace(b"</body>", add + b"</body>", 1) if b"</body>" in page else page + add


def cells_of(query: dict) -> dict:
    """`officecli query <xlsx> cell --json` -> {"Sheet!A1": {v, f, nf, t}}: what the editor needs to recalculate."""
    out = {}
    for r in query.get("data", {}).get("results", []):
        parts = str(r.get("path", "")).strip("/").split("/")
        if len(parts) != 2:
            continue
        f = r.get("format") or {}
        if f.get("empty"):
            continue
        c = {"t": f.get("type") or "String"}
        if f.get("formula"):
            c["f"] = f["formula"]
        v = f.get("value", f.get("cachedValue", r.get("text")))
        if v not in (None, ""):
            c["v"] = str(v)
        if f.get("numberformat"):
            c["nf"] = f["numberformat"]
        out[f"{parts[0]}!{parts[1]}"] = c
    return out


def cell_prop(text: str) -> dict:
    """What a typed cell becomes: "" clears it, "=..." a formula, else a value. A number as the preview shows it
    (120,000,000) is stored as the number, not as text."""
    if not text:
        return {"value": ""}
    if text.startswith("="):
        return {"formula": text[1:]}
    if re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", text):
        return {"value": text.replace(",", "")}
    return {"value": text}


SIZE = re.compile(r"\d{1,4}(\.\d{1,2})?pt")


def edit_op(c) -> dict | None:
    """One spreadsheet change from the preview -> an officecli set; None when it is not a well-formed one."""
    if re.fullmatch(r"/[^/]{1,100}/col\[[A-Z]{1,3}\]", c.cell) and c.width and SIZE.fullmatch(c.width):
        return {"command": "set", "path": c.cell, "props": {"width": c.width}}
    if re.fullmatch(r"/[^/]{1,100}/row\[[0-9]{1,7}\]", c.cell) and c.height and SIZE.fullmatch(c.height):
        return {"command": "set", "path": c.cell, "props": {"height": c.height}}
    if re.fullmatch(r"/[^/]{1,100}/[A-Z]{1,3}[0-9]{1,7}", c.cell) and not (c.width or c.height):
        return {"command": "set", "path": c.cell, "props": cell_prop(c.text.strip())}
    return None


class UserEdits:
    """Edits the user made in the app (a spreadsheet cell, ...) since the agent's last turn: told to the agent with
    their next message, as a note it sees but the chat does not show, so it does not work from the old contents."""
    name = "user_edits"

    def __init__(self):
        self.notes: list[str] = []

    def setup(self, api, config: dict) -> None:
        pass

    async def before_agent_start(self, payload: dict) -> dict:
        if not self.notes:
            return {}
        notes, self.notes = self.notes[-50:], []
        text = "[The user changed files in the app since your last turn:\n" + "\n".join(f"- {n}" for n in notes) + "]"
        return {"messages": [UserMessage(text, meta=True)]}


def image_sig(key: bytes, url: str) -> str:
    return hmac.new(key, b"image:" + url.encode(), hashlib.sha256).hexdigest()[:32]


def image_link(key: bytes, url: str) -> str:
    """/api/image link for a picture the server found: signed, so only those are fetched (no list kept in memory)."""
    return f"/api/image?u={urllib.parse.quote(url, safe='')}&s={image_sig(key, url)}"

