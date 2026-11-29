import re
import threading

import pytest

from simp_agent.memory_store import MdMemoryStore, MemoryLog, delete_user_memory


@pytest.fixture
def log(tmp_path):
    return MemoryLog(tmp_path / "log.db")


@pytest.fixture
def store(tmp_path, log):
    return MdMemoryStore(tmp_path / "mem", "u", "a", log)


def ops(log, op):
    return log._db.execute("select name, old from memory_log where op=?", (op,)).fetchall()


def test_write_read_roundtrip(store):
    assert store.write("diet-vegetarian", "User is vegetarian.", "User is vegetarian since Oct 2026", 3) == "written"
    f = store.read("diet-vegetarian")
    assert f["content"] == "User is vegetarian." and f["level"] == 3
    assert "- [diet-vegetarian](diet-vegetarian.md) [3] — User is vegetarian since Oct 2026" in (store.dir / "MEMORY.md").read_text()
    assert store.write("diet-vegetarian", "v2", "d", 3) == "updated"


@pytest.mark.parametrize("bad", ["../x", "a/b", "core", "memory", "Diet", "", "x" * 61])
def test_bad_name_refused(store, bad):
    with pytest.raises(ValueError):
        store.write(bad, "c", "d", 3)
    assert not any(store.dir.glob("*.md")) if store.dir.exists() else True


@pytest.mark.parametrize("lvl", [0, 6])
def test_bad_level_refused(store, lvl):
    with pytest.raises(ValueError):
        store.write("k", "c", "d", lvl)


def test_content_masked_and_cut(tmp_path, log):
    s = MdMemoryStore(tmp_path, "u", "a", log, mask=lambda t: t.replace("sk-123", "***"))
    s.write("k", "sk-123 " + "x" * 600, "d sk-123", 3)
    f = s.read("k")
    assert "sk-123" not in f["content"] + f["description"] and len(f["content"]) <= 500


def test_index_order_level_then_use_then_new(store):
    store.write("old-a", "c", "A", 3)
    store.write("new-b", "c", "B", 3)
    store.write("top", "c", "T", 5)
    store.read("old-a")
    store.read("old-a")
    store.write("newest-c", "c", "C", 3)
    assert [f["name"] for f in store.list()] == ["top", "old-a", "newest-c", "new-b"]


def test_prompt_pins_level5_beyond_n(store):
    store.write("allergy", "shrimp", "allergic to shrimp", 5)
    for i in range(60):
        store.write(f"f-{i:02d}", "c", f"fact {i}", 3)
    p = store.prompt()
    assert "[allergy]" in p and "[+10 older facts" in p
    assert p.count("(allergy.md)") == 1


def test_prompt_core_and_empty(store):
    assert store.prompt() == ""
    store.dir.mkdir(parents=True)
    (store.dir / "CORE.md").write_text("Likes terse answers.")
    assert "<core>\nLikes terse answers.\n</core>" in store.prompt()


def test_broken_frontmatter_skipped(store):
    store.write("good", "c", "d", 3)
    (store.dir / "bad.md").write_text("no frontmatter here")
    assert [f["name"] for f in store.list()] == ["good"]
    assert store.read("bad") is None


def test_delete_logs_old(store, log):
    store.write("k", "previous content", "d", 3)
    assert store.delete("k") is True and store.delete("k") is False
    assert ops(log, "delete") == [("k", "previous content")]
    assert "k.md" not in (store.dir / "MEMORY.md").read_text()


def test_search(store, log):
    store.write("a", "l1\nl2\nneedle here\nl4\nl5\nl6", "d", 3)
    store.write("b", "nothing", "d", 3)
    (hit,) = store.search("NEEDLE")
    assert hit["name"] == "a" and hit["lines"] == ["l1", "l2", "needle here", "l4", "l5"]
    assert store.search("needle", files_only=True)[0]["lines"] == []
    assert ops(log, "search_hit") == [("a", None)] * 2
    with pytest.raises(re.error):
        store.search("(")


def test_concurrent_writes_same_user(tmp_path, log):
    root = tmp_path / "m"
    stores = [MdMemoryStore(root, "u", "a", log), MdMemoryStore(root, "u", "a", log)]
    ts = [threading.Thread(target=stores[i % 2].write, args=(f"n-{i}", "c", "d", 3)) for i in range(20)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    text = (root / "u" / "a" / "MEMORY.md").read_text()
    assert all(f"(n-{i}.md)" in text for i in range(20))


def test_agent_session_provenance(tmp_path, log):
    s = MdMemoryStore(tmp_path, "u", "a", log, session_id="sess1")
    s.write("k", "c", "d", 3, provenance=["x"])
    assert s.read("k")["provenance"] == ["x", "sess1"]
    s.write("j", "c", "d", 3, by="dreamy", provenance=["x"])
    assert s.read("j")["provenance"] == ["x"]


def test_delete_user_memory(tmp_path, log):
    s = MdMemoryStore(tmp_path, "u", "a", log)
    MdMemoryStore(tmp_path, "v", "a", log).write("k", "c", "d", 3)
    s.write("k", "c", "d", 3)
    delete_user_memory(tmp_path, log, "u")
    assert not (tmp_path / "u").exists() and (tmp_path / "v").exists()
    assert log._db.execute("select count(*) from memory_log where user_id='u'").fetchone()[0] == 0
    assert log._db.execute("select count(*) from memory_log where user_id='v'").fetchone()[0] == 1
