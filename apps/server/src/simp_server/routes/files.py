"""The user's workspace files, the preview app (/p/{token}/...) with office rendering, and cell edits."""

from __future__ import annotations

import asyncio
import hashlib
import html
import json
import mimetypes
import secrets
import tempfile
import time
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import Response

from .. import protocol as p
from ..preview import XLSX_EDITOR, cells_of, edit_op, with_edit_script
from ..prompts import FREEZE_OFF, RENDER_FAILED
from simp_agent.coding.tools import fit_image

PREVIEW_TTL = 600  # seconds a preview token lives


def mount(app: FastAPI, settings: dict, mgr, user, files, quota, sandbox) -> None:
    async def fs(coro):
        try:
            return await coro
        except PermissionError as e:
            raise HTTPException(403, str(e)) from None
        except (FileNotFoundError, NotADirectoryError) as e:
            raise HTTPException(404, str(e)) from None
        except IsADirectoryError as e:
            raise HTTPException(400, str(e)) from None

    @app.get("/api/sessions/{sid}/files")
    @app.get("/api/files")  # the workspace is the user's: the Files page works before any session
    async def list_files(sid: str = "", path: str = ".", u=Depends(user)):
        if sid:  # a session route: ownership (and the one-time workspace migration); no sandbox starts
            await mgr.get(u, sid)
        return await fs(files.list(u["id"], path))

    @app.get("/api/sessions/{sid}/files/raw")
    @app.get("/api/files/raw")
    async def download(path: str, sid: str = "", u=Depends(user)):
        if sid:
            await mgr.get(u, sid)
        data = await fs(files.read(u["id"], path))
        mt = mimetypes.guess_type(path)[0] or "application/octet-stream"
        # allowlist: never render active content (html/svg/xml...) on the API origin
        if mt.startswith("text/"):
            mt = "text/plain"
        elif not (mt.startswith("image/") and mt != "image/svg+xml" or mt in ("application/pdf", "application/json")):
            mt = "application/octet-stream"
        return Response(data, media_type=mt, headers={"X-Content-Type-Options": "nosniff"})

    @app.post("/api/sessions/{sid}/preview")
    @app.post("/api/preview")
    async def make_preview(sid: str = "", u=Depends(user)):
        if sid:
            await mgr.get(u, sid)
        now = time.time()
        for t in [t for t, (_, exp) in previews.items() if exp < now]:
            del previews[t]
        token = secrets.token_urlsafe(32)
        previews[token] = (u["id"], now + PREVIEW_TTL)
        web = settings.get("web", dict())  # preview_url: the preview origin behind a proxy, e.g. https://preview.example.com
        return {"base": f"{web.get('preview_url') or f'http://localhost:{web.get('preview_port', 8767)}'}/p/{token}/"}

    # ponytail: tokens live in memory, lost on restart (they last 10 min anyway)
    previews: dict[str, tuple[str, float]] = dict()  # token -> (user id, expires at)
    preview = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.preview = preview

    office_sem = asyncio.Semaphore(settings.get("web", dict()).get("office_render_concurrency", 4))
    preview_headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}

    async def office_cells(uid: str, path: str, data: bytes) -> dict:
        """The cells of an .xlsx for the preview's editor (see cells_of), cached like the rendered page."""
        key = hashlib.sha256(f"{uid}\0{path}\0{hashlib.sha256(data).hexdigest()}".encode()).hexdigest()
        cached = Path(settings["data_dir"]) / "preview-cache" / f"{key}.cells.json"
        if cached.exists():
            return json.loads(cached.read_text())
        async with office_sem:
            with tempfile.TemporaryDirectory() as tmp:
                src = Path(tmp) / "in.xlsx"
                src.write_bytes(data)
                cli = settings.get("web", dict()).get("officecli", "officecli")
                proc = await asyncio.create_subprocess_exec(cli, "query", str(src), "cell", "--json",
                                                            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
                out, _ = await asyncio.wait_for(proc.communicate(), 20)
        try:
            cells = cells_of(json.loads(out))
        except ValueError:
            cells = {}
        cached.parent.mkdir(parents=True, exist_ok=True)
        cached.write_text(json.dumps(cells, ensure_ascii=False))
        return cells

    async def render_office(uid: str, path: str, data: bytes) -> bytes:
        """docx/xlsx/pptx -> HTML with `officecli view <file> html`, cached on disk by user+path+content hash."""
        if len(data) > 20 * 2**20:
            raise HTTPException(503, "file too large to preview")
        key = hashlib.sha256(f"{uid}\0{path}\0{hashlib.sha256(data).hexdigest()}".encode()).hexdigest()
        cached = Path(settings["data_dir"]) / "preview-cache" / f"{key}.html"
        if cached.exists():
            return cached.read_bytes()
        async with office_sem:
            with tempfile.TemporaryDirectory() as tmp:
                src = Path(tmp) / f"in{Path(path).suffix.lower()}"
                src.write_bytes(data)
                try:
                    proc = await asyncio.create_subprocess_exec(
                        settings.get("web", dict()).get("officecli", "officecli"), "view", str(src), "html",
                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
                except OSError:
                    raise HTTPException(503, "preview renderer not available") from None
                try:
                    out, _ = await asyncio.wait_for(proc.communicate(), 20)
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()
                    raise HTTPException(503, "preview render timed out") from None
        if proc.returncode or not out:
            raise HTTPException(503, "preview render failed")
        if Path(path).suffix.lower() == ".xlsx":  # OfficeCLI's frozen panes overlap the scrolled cells: scroll as one table
            out = out.replace(b"</head>", FREEZE_OFF + b"</head>", 1)
        cached.parent.mkdir(parents=True, exist_ok=True)
        cached.write_bytes(out)  # ponytail: no size cap / LRU, add when the cache dir grows too big
        return out

    @preview.get("/x/xlsx-editor.js")
    async def xlsx_editor():
        return Response(XLSX_EDITOR.read_bytes(), media_type="text/javascript",
                        headers={"Cache-Control": "public, max-age=31536000, immutable",  # ?v= changes with it
                                 "X-Content-Type-Options": "nosniff"})

    @preview.get("/p/{token}/{path:path}")
    async def serve_preview(token: str, path: str, render: str = ""):
        uid, exp = previews.get(token, (None, 0))
        if uid is None or exp < time.time():
            raise HTTPException(404)
        data = await fs(files.read(uid, path))  # files.read refuses .., absolute and symlink escapes
        if render == "html" and Path(path).suffix.lower() in (".docx", ".xlsx", ".pptx"):
            try:
                out = await render_office(uid, path, data)
                if path.lower().endswith(".xlsx"):  # cells edit in place (see XLSX_EDITOR)
                    out = with_edit_script(out, await office_cells(uid, path, data))
            except HTTPException as e:  # shown inside the preview frame; the panel header has Download
                return Response(RENDER_FAILED.replace("{why}", html.escape(str(e.detail))), 503, media_type="text/html",
                                headers=preview_headers)
            return Response(out, media_type="text/html", headers=preview_headers)
        return Response(data, media_type=mimetypes.guess_type(path)[0] or "application/octet-stream",
                        headers=preview_headers)

    @app.put("/api/sessions/{sid}/files/raw")
    @app.put("/api/files/raw")
    async def upload(path: str, request: Request, sid: str = "", u=Depends(user)):
        if sid:
            await mgr.get(u, sid)
        limit = settings.get("files_max_bytes", 20_000_000)  # one request: ~20 MB (the web app checks the same)
        if int(request.headers.get("content-length") or 0) > limit:
            raise HTTPException(413, f"file larger than {limit} bytes")
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > limit:
                raise HTTPException(413, f"file larger than {limit} bytes")
        data = await asyncio.to_thread(fit_image, bytes(data), path)  # a picture is kept small from the start
        if not await quota.fits(u["id"], len(data)):
            raise HTTPException(507, "workspace full: delete some files first")
        await fs(files.write(u["id"], path, bytes(data)))
        await quota.added(u["id"], len(data))
        if hasattr(sandbox, "web_changed"):
            sandbox.web_changed(u["id"])  # sync mode: the running sandbox takes the file in before its next call
        return {"ok": True}

    @app.post("/api/sessions/{sid}/office/cells")
    async def edit_cells(sid: str, e: p.CellEdits, u=Depends(user)):
        """Saving the cells edited in a spreadsheet preview, all at once: officecli writes the values and formulas
        (or clears cells) into the .xlsx in the workspace and recalculates every formula; the preview reloads from it."""
        run = await mgr.get(u, sid)
        if not e.path.lower().endswith(".xlsx"):
            raise HTTPException(400, "only .xlsx cells can be edited here")
        if not e.edits:
            return {"ok": True}
        if bad := [c.cell for c in e.edits if not edit_op(c)]:
            raise HTTPException(400, f"cells must look like /Sheet1/B3, /Sheet1/col[C] or /Sheet1/row[5]: {bad[:3]}")
        if run.busy:  # the agent may be writing this file: one writer at a time
            raise HTTPException(409, "the agent is working: edit when it is done")
        data = await fs(files.read(u["id"], e.path))
        cli = settings.get("web", dict()).get("officecli", "officecli")
        async with office_sem:
            with tempfile.TemporaryDirectory() as tmp:
                f = Path(tmp) / "book.xlsx"
                f.write_bytes(data)
                async def batch(ops: list) -> list:
                    """One officecli batch, then close (it writes the file). Returns the errors."""
                    proc = await asyncio.create_subprocess_exec(
                        cli, "batch", str(f), "--json", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.STDOUT)
                    out, _ = await asyncio.wait_for(proc.communicate(json.dumps(ops).encode()), 30)
                    close = await asyncio.create_subprocess_exec(cli, "close", str(f), stdout=asyncio.subprocess.DEVNULL,
                                                                 stderr=asyncio.subprocess.DEVNULL)
                    await close.wait()
                    try:
                        res = json.loads(out)
                        bad = [r.get("error") for r in res.get("data", {}).get("results", []) if not r.get("success")]
                    except ValueError:
                        bad = [out.decode(errors="replace")[-300:]]
                    return bad or (["officecli failed"] if proc.returncode else [])

                ops = [edit_op(c) for c in e.edits]
                if failed := await batch(ops):
                    raise HTTPException(400, f"could not save: {'; '.join(map(str, failed[:3]))}")
                # the edits leave the formulas that depend on those cells without a stored value (viewers that don't
                # calculate show them empty); a second write, of a throwaway cell, recalculates and stores them all
                tmp_cell = "/" + e.edits[0].cell.strip("/").split("/")[0] + "/XFD1"
                await batch([{"command": "set", "path": tmp_cell, "props": {"value": "x"}},
                             {"command": "remove", "path": tmp_cell}])
                new = f.read_bytes()
        if not await quota.fits(u["id"], max(0, len(new) - len(data))):
            raise HTTPException(507, "workspace full: delete some files first")
        await fs(files.write(u["id"], e.path, new))
        await quota.added(u["id"], len(new) - len(data))
        if hasattr(sandbox, "web_changed"):
            sandbox.web_changed(u["id"])
        for c in e.edits:
            sheet, ref = c.cell.strip("/").split("/")
            t = c.text.strip()
            run.user_edits.notes.append(
                f"{e.path} {sheet} {ref} width {c.width}" if c.width else f"{e.path} {sheet} {ref} height {c.height}"
                if c.height else f"{e.path} {sheet}!{ref} " + (f"set to {t!r}" if t else "cleared"))
        return {"ok": True}

    @app.delete("/api/sessions/{sid}/files")
    @app.delete("/api/files")
    async def delete_file(path: str, sid: str = "", u=Depends(user)):
        """A file or a folder. Works while the workspace is full (that is how the user makes room)."""
        if sid:
            await mgr.get(u, sid)
        await fs(files.delete(u["id"], path))
        if hasattr(sandbox, "web_changed"):
            sandbox.web_changed(u["id"])
        await quota.recount(u["id"])  # the next sandbox call remounts /work read-write if there is room now
        return await quota.usage(u["id"])

    @app.get("/api/workspace")
    async def workspace_usage(u=Depends(user)):
        return await quota.usage(u["id"])
