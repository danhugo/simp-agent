"""Memory as Markdown: one file per fact, a MEMORY.md index built by code, uses recorded in memory_log."""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
from datetime import date
from pathlib import Path

MEM_ITEM_MAX = 500
DESC_MAX = 200
INDEX_LINES = 50
NAME_RE = re.compile(r"[a-z0-9-]{1,60}")
RESERVED = {"memory", "core"}

# ponytail: locks live in RAM of one server process; use a shared lock (SQLite row or Redis) when a second server process is added.
_LOCKS: dict[str, threading.RLock] = {}  # re-entrant: patch() holds it around write()
_LOCKS_GUARD = threading.Lock()


def _lock(user_id: str) -> threading.RLock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(user_id, threading.RLock())


class MemoryLog:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        self._db.execute(
            "create table if not exists memory_log(user_id, agent_id, at real, op, name, by, session_id, query, old)"
        )

    def _run(self, sql: str, args: tuple = ()):
        with self._lock, self._db:
            return self._db.execute(sql, args).fetchall()

    def add(self, user_id, agent_id, op, name, by, session_id=None, query=None, old=None) -> None:
        self._run("insert into memory_log values(?,?,?,?,?,?,?,?,?)",
                  (user_id, agent_id, time.time(), op, name, by, session_id, query, old))

    def uses_30d(self, user_id, agent_id) -> dict[str, int]:
        rows = self._run(
            "select name, count(*) from memory_log where user_id=? and agent_id=? and at>=? "
            "and op in ('read','search_hit') group by name",
            (user_id, agent_id, time.time() - 30 * 86400))
        return dict(rows)

    def close(self) -> None:
        self._db.close()

    def delete_user(self, user_id) -> None:
        self._run("delete from memory_log where user_id=?", (user_id,))

    def delete_agent(self, user_id, agent_id) -> None:
        self._run("delete from memory_log where user_id=? and agent_id=?", (user_id, agent_id))


def _parse(text: str, name: str) -> dict | None:
    head, sep, body = text.partition("\n---\n") if text.startswith("---\n") else ("", "", "")
    if not sep:
        return None
    meta = dict(l.partition(": ")[::2] for l in head[4:].splitlines() if ": " in l)
    try:
        prov = meta["provenance"].strip("[]")
        return {"name": name, "description": meta["description"], "level": int(meta["level"]),
                "provenance": [p.strip() for p in prov.split(",") if p.strip()],
                "updated": meta["updated"], "content": body}
    except (KeyError, ValueError):
        return None


def _line(f: dict) -> str:
    return f"- [{f['name']}]({f['name']}.md) [{f['level']}] — {f['description']}"


class MdMemoryStore:
    def __init__(self, root: Path, user_id: str, agent_id: str, log: MemoryLog, mask=lambda t: t,
                 session_id: str | None = None):
        self.dir = Path(root) / user_id / agent_id
        self.user_id, self.agent_id, self.log, self.mask, self.session_id = user_id, agent_id, log, mask, session_id

    def _log(self, op, name, by, **kw):
        self.log.add(self.user_id, self.agent_id, op, name, by, self.session_id, **kw)

    def _load(self, name: str) -> dict | None:
        try:
            return _parse((self.dir / f"{name}.md").read_text(encoding="utf-8"), name)
        except (OSError, UnicodeDecodeError):
            return None

    def write(self, name, content, description, level, by="agent", provenance=None) -> str:
        if not NAME_RE.fullmatch(name or "") or name in RESERVED:
            raise ValueError(f"bad name {name!r}: use a-z, 0-9 and '-', up to 60 chars; 'memory' and 'core' are reserved")
        if not isinstance(level, int) or isinstance(level, bool) or not 1 <= level <= 5:
            raise ValueError("level must be an integer 1..5")
        content = self.mask(content)[:MEM_ITEM_MAX]
        desc = " ".join(self.mask(description).split())[:DESC_MAX]
        with _lock(self.user_id):
            self.dir.mkdir(parents=True, exist_ok=True)
            path = self.dir / f"{name}.md"
            try:
                old = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                old = None
            if provenance is not None:
                prov = list(provenance)
            else:
                prev = _parse(old, name) if old is not None else None
                prov = list(prev["provenance"]) if prev else []
            if by == "agent" and self.session_id and self.session_id not in prov:
                prov.append(self.session_id)
            text = (f"---\nname: {name}\ndescription: {desc}\nlevel: {level}\nprovenance: [{', '.join(prov)}]\n"
                    f"updated: {date.today().isoformat()}\n---\n{content}")
            self._atomic(path, text)
            self._reindex()
            self._log("write" if old is None else "update", name, by, old=old)
        return "written" if old is None else "updated"

    def patch(self, name, content=None, description=None, level=None, by="user") -> bool:
        """Change given fields of one fact (load + write under one lock); False if it is missing."""
        if not NAME_RE.fullmatch(name or "") or name in RESERVED:
            return False
        with _lock(self.user_id):
            f = self._load(name)
            if not f:
                return False
            if content is None and description is None and level is None:
                return True
            self.write(name, f["content"] if content is None else content,
                       f["description"] if description is None else description,
                       f["level"] if level is None else level, by, f["provenance"])
        return True

    def _atomic(self, path: Path, text: str) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.dir, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def _reindex(self) -> None:
        self._atomic(self.dir / "MEMORY.md", "\n".join(_line(f) for f in self.list()) + "\n")

    def read(self, name) -> dict | None:
        f = self._load(name) if NAME_RE.fullmatch(name or "") else None
        if f:
            self._log("read", name, "agent")
        return f

    def delete(self, name, by="agent") -> bool:
        if not NAME_RE.fullmatch(name or "") or name in RESERVED:
            return False
        with _lock(self.user_id):
            path = self.dir / f"{name}.md"
            try:
                old = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return False
            path.unlink(missing_ok=True)
            self._reindex()
            self._log("delete", name, by, old=old)
        return True

    def list(self) -> list[dict]:
        facts = []
        for p in self.dir.glob("*.md") if self.dir.exists() else []:
            if p.stem.upper() in ("MEMORY", "CORE"):
                continue
            try:
                f = _parse(p.read_text(encoding="utf-8"), p.stem)
                if f:
                    facts.append(f | {"_mt": p.stat().st_mtime_ns})
            except (OSError, UnicodeDecodeError):
                continue
        uses = self.log.uses_30d(self.user_id, self.agent_id)
        facts.sort(key=lambda f: (f["updated"], f.pop("_mt")), reverse=True)  # date has no time: mtime breaks same-day ties
        facts.sort(key=lambda f: (f["level"], uses.get(f["name"], 0)), reverse=True)
        return facts

    def search(self, pattern, files_only=False) -> list[dict]:
        rx = re.compile(pattern, re.IGNORECASE)
        hits = []
        for f in self.list():
            lines = f["content"].splitlines()
            idx = [i for i, l in enumerate(lines) if rx.search(l)]
            if not idx and not rx.search(f["name"] + "\n" + f["description"]):
                continue
            keep = sorted({j for i in idx for j in range(max(0, i - 2), min(len(lines), i + 3))})
            hits.append({"name": f["name"], "lines": [] if files_only else [lines[j] for j in keep] or [f["description"]]})
            self._log("search_hit", f["name"], "agent", query=pattern)
        return hits

    def prompt(self) -> str:
        facts = self.list()
        pinned = [f for f in facts if f["level"] == 5]
        rest = [f for f in facts if f["level"] != 5]
        lines = [_line(f) for f in pinned + rest[:INDEX_LINES]]
        if len(rest) > INDEX_LINES:
            lines.append(f"[+{len(rest) - INDEX_LINES} older facts: use memory_search]")
        core = self.dir / "CORE.md"
        out = f"<core>\n{core.read_text(encoding="utf-8").strip()}\n</core>\n" if core.exists() else ""
        if lines:
            out += "<memory>\n" + "\n".join(lines) + "\n</memory>"
        return out


def delete_user_memory(root: Path, log: MemoryLog, user_id: str) -> None:
    if not user_id or "/" in user_id or user_id in (".", ".."):
        raise ValueError(f"unsafe user_id {user_id!r}")
    with _lock(user_id):
        shutil.rmtree(Path(root) / user_id, ignore_errors=True)
        log.delete_user(user_id)
