# Memory wiki, step 1: Markdown fact store Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the `memories` table and JSONL store with one Markdown file per fact per agent, a code-built `MEMORY.md` index, a `memory_log`, and four memory tools.

**Architecture:** One `MdMemoryStore` class in `simp_agent` (shared by CLI and server), bound to one agent folder. Writes go through one path (guard → atomic file write → rebuild index → log row), under a per-user `threading.Lock`, called via `asyncio.to_thread`. The server binds `(user_id, agent_id)`; the REST API and web page move from row ids to fact names.

**Tech Stack:** Python 3, stdlib `sqlite3`, `re`, `threading`; FastAPI; React (apps/web).

**Spec:** `docs/superpowers/2026-11-19-memory-wiki-design.md` (build order step 1 only; steps 2 `session_search` and 3 dreamy/CORE.md get their own plans).

## Global Constraints

- Folder: `<data_dir>/memory/<user_id>/<agent_id>/` on the server; `~/.simp_agent/memory/` root on CLI. Never under `workspaces/`.
- Name: `^[a-z0-9-]{1,60}$`; `memory` and `core` reserved.
- Fact content max 500 chars (`MEM_ITEM_MAX`), cut not refused, after `mask()`.
- `level` int 1..5. Frontmatter keys: `name, description, level, provenance, updated` (`updated` = `YYYY-MM-DD`).
- Index line: `- [<name>](<name>.md) [<level>] — <description>`; order: level desc, then reads+search_hits in last 30 days desc, then `updated` desc.
- Prompt: `MEM_NOTE`, then `<core>` (CORE.md if present) and `<memory>`: all level-5 lines, then first N=50 index lines (no repeats), then `[+K older facts: use memory_search]`.
- `memory_log(user_id, agent_id, at, op, name, by, session_id, query, old)`; op ∈ write|update|delete|read|search_hit|dream; by ∈ agent|dreamy|user.
- Old memory data is dropped, not migrated.
- No `scope` anywhere; nothing shared between agents.

## Review Focus

- Path tricks in names (`../x`, `a/b`, `CORE`, empty) → refused before touching disk. (Task 1 test)
- A fact file edited by hand with broken frontmatter → skipped in the index, other facts still load. (Task 1 test)
- Two threads writing different facts of one user at once → both in `MEMORY.md`. (Task 1 test)
- `memory_search` with an invalid regex (`"("`) → returns an error string, no crash. (Task 2 test)
- Agent X's tools never see agent Y's facts (same user). (Task 3 test)

---

### Task 1: `MdMemoryStore` (files, guard, index, log)

**Files:**
- Create: `packages/simp_agent/src/simp_agent/memory_store.py`
- Test: `packages/simp_agent/tests/test_memory_store.py`

**Interfaces:**
- Produces:
  - `MEM_ITEM_MAX = 500`, `INDEX_LINES = 50`, `NAME_RE`
  - `class MemoryLog(path: Path)`: `add(user_id, agent_id, op, name, by, session_id=None, query=None, old=None) -> None`; `uses_30d(user_id, agent_id) -> dict[str, int]` (read + search_hit counts); `delete_user(user_id)`; `delete_agent(user_id, agent_id)`. Own sqlite file, `check_same_thread=False`, guarded by an internal lock.
  - `class MdMemoryStore(root: Path, user_id: str, agent_id: str, log: MemoryLog, mask=lambda t: t, session_id: str | None = None)`; folder = `root/user_id/agent_id`.
    - `write(name, content, description, level, by="agent", provenance: list[str] | None = None) -> str` ("written"/"updated"); raises `ValueError` on bad name or level. If `by == "agent"` and `session_id`, appends `session_id` to provenance.
    - `read(name) -> dict | None` (keys: name, description, level, provenance, updated, content); logs `read`.
    - `delete(name, by="agent") -> bool`; log row keeps `old`.
    - `search(pattern, files_only=False) -> list[dict]` (`{"name", "lines": [str]}` with 2 lines context); logs one `search_hit` per file; raises `re.error`.
    - `list() -> list[dict]` (all facts, index order).
    - `prompt() -> str` (the `<core>`/`<memory>` block, "" if no facts and no core).
  - module fn `delete_user_memory(root: Path, log: MemoryLog, user_id: str) -> None` (rmtree folder + log rows).

- [ ] **Step 1: Write failing tests**

```python
def test_write_read_roundtrip(store):       # store fixture: tmp root, user "u", agent "a"
    store.write("diet-vegetarian", "User is vegetarian.", "User is vegetarian since Oct 2026", 3)
    f = store.read("diet-vegetarian")
    assert f["content"] == "User is vegetarian." and f["level"] == 3
    assert "- [diet-vegetarian](diet-vegetarian.md) [3] — User is vegetarian since Oct 2026" in (store.dir / "MEMORY.md").read_text()

@pytest.mark.parametrize("bad", ["../x", "a/b", "core", "memory", "Diet", "", "x" * 61])
def test_bad_name_refused(store, bad):
    with pytest.raises(ValueError): store.write(bad, "c", "d", 3)
    assert not any(store.dir.glob("*.md")) if store.dir.exists() else True

def test_content_masked_and_cut(tmp_path):  # mask=lambda t: t.replace("sk-123", "***")
    s.write("k", "sk-123 " + "x" * 600, "d sk-123", 3)
    f = s.read("k"); assert "sk-123" not in f["content"] + f["description"] and len(f["content"]) <= 500

def test_index_order_level_then_use_then_new(store): ...   # level 5 first; among level 3, the one read twice before the newer unread one
def test_prompt_pins_level5_beyond_n(store):  # 60 level-3 facts + 1 old level-5 → level-5 line in prompt, "[+10 older facts" present
def test_broken_frontmatter_skipped(store):   # write "bad.md" by hand with no '---' → list() has the other facts, no exception
def test_delete_logs_old(store):              # after delete, log row op=delete has old == previous content
def test_concurrent_writes_same_user(tmp_path):  # 2 stores same user/agent, 20 threads × distinct names → all 20 lines in MEMORY.md
def test_agent_session_provenance(store_with_session):  # provenance contains session id
def test_delete_user_memory(...)               # folder gone, no log rows for user
```

- [ ] **Step 2: Run, verify fail**

Run: `cd packages/simp_agent && uv run pytest tests/test_memory_store.py -q` → FAIL (import error).

- [ ] **Step 3: Implement `memory_store.py`**

Frontmatter: write/parse by hand (`---` lines, `key: value`, provenance as `[a, b]`); no YAML dependency. Atomic write: `tempfile` in the same folder + `os.replace`. Per-user lock: module dict `_LOCKS: dict[str, threading.Lock]` keyed by `user_id`, created under a module lock. `write`/`delete` hold it for guard → file → rebuild `MEMORY.md` → log. Reads take no lock. Add `# ponytail: locks live in RAM of one server process; use a shared lock (SQLite row or Redis) when a second server process is added.`

- [ ] **Step 4: Run, verify pass** — same command, all PASS.

- [ ] **Step 5: Commit** `memory: MdMemoryStore with md facts, MEMORY.md index and memory_log`

### Task 2: Memory plugin tools and rules (replace JSONL)

**Files:**
- Modify: `packages/simp_agent/src/simp_agent/plugins/memory.py` (delete `MemoryStore` protocol, `FileMemoryStore`, old tools)
- Modify: `packages/simp_agent/src/simp_agent/plugins/__init__.py` (exports)
- Test: `packages/simp_agent/tests/test_memory.py` (rewrite)

**Interfaces:**
- Consumes: `MdMemoryStore`, `MemoryLog` (Task 1).
- Produces: `Memory(store: MdMemoryStore | None = None)`; CLI default `MdMemoryStore(Path(config.get("dir","~/.simp_agent/memory")).expanduser(), "local", config.get("agent","default"), MemoryLog(root/"log.db"))`. Tools (all run via `asyncio.to_thread`):
  - `memory_search(pattern, files_only?)`, parallel=True; bad regex → `"error: bad pattern: ..."`.
  - `memory_read(name)` → file text or `"not found"`.
  - `memory_write(name, content, description, level)` → `"written"`/`"updated"` or `"error: ..."`.
  - `memory_delete(name)` → `"deleted"`/`"not found"`.

- [ ] **Step 1: Write failing tests** — `test_tools_registered` (exactly the four names), `test_write_then_prompt_shows_line`, `test_bad_regex_returns_error`, `test_write_bad_name_returns_error`, `test_prompt_contains_rules_and_mem_note`.
- [ ] **Step 2: Run, verify fail** — `uv run pytest tests/test_memory.py -q`.
- [ ] **Step 3: Implement.** `RULES`: keep today's text minus scopes, plus the spec's "Agent in chat" bullets (facts in passing, everyday life, record what a change replaced, keep specifics, relative time → date, never infer age/gender from name, reuse an existing name, set level 5 for health/safety/hard limits) and the read-or-search rule (index line matches → `memory_read`; else `memory_search`; check memory before asking something personal). Move `MEM_NOTE` here from `store.py`. `prompt()` = `RULES + "\n\n" + store.prompt()`.
- [ ] **Step 4: Run, verify pass**, plus `uv run pytest -q` for the whole package.
- [ ] **Step 5: Commit** `memory: four md memory tools, drop JSONL store`

### Task 3: Server binding, drop `memories` table, backup, delete

**Files:**
- Modify: `apps/server/src/simp_server/server.py:269` (use `MdMemoryStore`), `:61` imports
- Modify: `apps/server/src/simp_server/store.py` (remove `DbMemoryStore`, `memories` table + methods, `MEM_NOTE`; add `DROP TABLE IF EXISTS memories` in schema setup)
- Modify: `apps/server/src/simp_server/ops.py:49` (add `"memory"` to backup list)
- Test: `apps/server/tests/test_memory.py` (rewrite)

**Interfaces:**
- Consumes: Task 1, Task 2.
- Produces: `mgr.mem_root = Path(data_dir)/"memory"`, `mgr.mem_log = MemoryLog(mem_root/"log.db")`; per chat `MdMemoryStore(mgr.mem_root, row["user_id"], row["agent_id"], mgr.mem_log, mgr.redact.mask, session_id=row["id"])`. User deletion and agent deletion (where they exist in `store.py`/`server.py`) call `delete_user_memory` / `log.delete_agent` + rmtree.

- [ ] **Step 1: Write failing tests** — `test_fact_from_chat_a_seen_in_chat_b` (fake LLM writes in chat A; chat B prompt contains the line), `test_agent_x_not_visible_to_agent_y`, `test_secret_masked_in_memory_write`, `test_memory_chat_never_starts_sandbox`, `test_backup_includes_memory`. Close the store in each test (memory: merge only on green CI).
- [ ] **Step 2: Run, verify fail** — `cd apps/server && uv run pytest tests/test_memory.py -q`.
- [ ] **Step 3: Implement** as in Interfaces.
- [ ] **Step 4: Run whole server suite** — `uv run pytest -q`, all PASS. Restart local simp-server :8766.
- [ ] **Step 5: Commit** `server: md memory per agent folder, drop memories table`

### Task 4: REST API by fact name

**Files:**
- Modify: `apps/server/src/simp_server/server.py:1005-1030`
- Test: `apps/server/tests/test_memory.py`

**Interfaces:**
- Produces (all take `?agent=<agent_id>`, default = user's default agent; 404 if the agent is not the user's):
  - `GET /api/memories` → `[{name, description, level, updated, content, provenance}]` in index order
  - `GET /api/memories/export` → same, as attachment
  - `POST /api/memories` body `{name, content, description, level}` → `{"result": "written"|"updated"}`, `by="user"`; bad name → 400
  - `PATCH /api/memories/{name}` body `{content?, description?, level?}` → 404 if missing
  - `DELETE /api/memories/{name}` → 404 if missing
  - `DELETE /api/memories` → delete all memory of the user (`delete_user_memory`) and write one `op=dream` row per agent with `query="memory deleted by user; learn only from new chats"`
- All file calls via `asyncio.to_thread`.

- [ ] **Step 1: Failing tests** — one per endpoint, plus `test_delete_all_leaves_no_files_and_one_dream_row_per_agent`, `test_other_users_agent_404`.
- [ ] **Step 2: Run, verify fail.**
- [ ] **Step 3: Implement.** `MemoryEdit` model → `name: str = Field(pattern=NAME_RE.pattern)`, `content` max 500, `description` max 200, `level: int = Field(3, ge=1, le=5)`.
- [ ] **Step 4: Run server suite, PASS; restart :8766.**
- [ ] **Step 5: Commit** `server: memory REST API by fact name`

### Task 5: Web Memory page

**Files:**
- Modify: `apps/web/src/api.ts:28-29,143-154`, `apps/web/src/Memory.tsx`
- Test: `apps/web/src/memory.test.ts`

**Interfaces:**
- Consumes: Task 4 endpoints.
- Produces: `MemoryItem { name; description; level: 1|2|3|4|5; updated: string; content: string; provenance: string[] }`; `api.memories(agent?)`, `addMemory(m, agent?)`, `editMemory(name, patch, agent?)`, `deleteMemory(name, agent?)`, `deleteAllMemory()`, `exportMemories(agent?)`.

- [ ] **Step 1: Failing tests** — update `memory.test.ts` to the new shape (list sorted as given, level badge text, no "About you"/"Simp's notes" tabs).
- [ ] **Step 2: Run** `cd apps/web && npx vitest run src/memory.test.ts` → FAIL.
- [ ] **Step 3: Implement.** Agent picker at top (default agent first); list shows name, level, description, expandable content; edit form has name (create only), description, level 1–5, content; "Delete all memory" with a warning that offers turning memory off. Remove the global/agent view toggle.
- [ ] **Step 4: Run** vitest + `npx tsc --noEmit`, PASS. Check the page in the browser on local vite.
- [ ] **Step 5: Commit** `web: memory page over fact files, per agent`

### Task 6: Branch, PR, release note

- [ ] Push branch `memory-wiki-step1`, open PR to `master` (never push to master).
- [ ] `gh pr checks` green before merge.
- [ ] Add a short guidebook changelog line in `docs/guidebook/changelog.md`.
