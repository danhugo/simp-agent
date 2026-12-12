"""The user's skills and the server's skill library (/api/skills, /api/skill-library)."""

from __future__ import annotations

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import PlainTextResponse

from ..user_skills import BUILTIN


def mount(app: FastAPI, mgr, store, user) -> None:
    def skill_row(s: dict) -> dict:
        return {k: s[k] for k in ("name", "label", "description", "version", "source", "license")}

    @app.get("/api/skills")  # the user's own skills
    async def list_skills(u=Depends(user)):
        off = await store.disabled_skills(u["id"])
        mine = await mgr.uskills.load(u["id"])
        return [{**skill_row(s), "enabled": n not in off,
                 "update": n in mgr.uskills.lib and mgr.uskills.lib[n]["version"] != s["version"]}
                for n, s in sorted(mine.items(), key=lambda x: x[1]["label"].lower()) if n not in BUILTIN]

    @app.get("/api/skill-library")  # the server's catalog; added = already in the user's skills
    async def skill_library(u=Depends(user)):
        mine = await mgr.uskills.load(u["id"])
        return [{**skill_row(s), "added": n in mine} for n, s in sorted(mgr.uskills.lib.items(), key=lambda x: x[1]["label"].lower())
                if n not in BUILTIN]

    TEXT_MAX = 512_000  # bigger files are listed but not shown

    def _text(data: bytes) -> str | None:
        if len(data) > TEXT_MAX or b"\0" in data[:8192]:
            return None
        try:
            return data.decode()
        except UnicodeDecodeError:
            return None

    @app.get("/api/skills/{name}/files")  # what is inside a skill: ?library=1 for one not added yet
    async def skill_files(name: str, library: bool = False, u=Depends(user)):
        try:
            meta, files = await mgr.uskills.browse(u["id"], name, library)
        except LookupError:
            raise HTTPException(404, "no such skill") from None
        return {**skill_row(meta), "files": [{"path": p, "size": len(d), "text": _text(d) is not None}
                                             for p, d in sorted(files.items())]}

    @app.get("/api/skills/{name}/file")  # one file's text (?path=, ?library=1); binary or huge: 415
    async def skill_file(name: str, path: str, library: bool = False, u=Depends(user)):
        try:
            _, files = await mgr.uskills.browse(u["id"], name, library)
        except LookupError:
            raise HTTPException(404, "no such skill") from None
        if path not in files:
            raise HTTPException(404, "no such file")
        text = _text(files[path])
        if text is None:
            raise HTTPException(415, "not a text file, or too big to show")
        return PlainTextResponse(text)

    @app.delete("/api/skills/{name}")
    async def remove_skill(name: str, u=Depends(user)):
        try:
            await mgr.uskills.remove(u["id"], name)
        except LookupError:
            raise HTTPException(404, "no such skill") from None
        await store.set_skill_disabled(u["id"], name, False)  # added again later: on
        return {"ok": True}

    @app.post("/api/skills/{name}/{action}")  # add (or update) from the library; enable / disable one of yours
    async def skill_action(name: str, action: str, u=Depends(user)):
        if action == "add":
            try:
                await mgr.uskills.add(u["id"], name)
            except LookupError:
                raise HTTPException(404, "no such skill") from None
            return {"ok": True}
        if action not in ("enable", "disable") or name in BUILTIN or name not in await mgr.uskills.load(u["id"]):
            raise HTTPException(404, "no such skill")
        await store.set_skill_disabled(u["id"], name, action == "disable")
        return {"ok": True}
