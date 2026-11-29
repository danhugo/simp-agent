import re
import threading

import pytest

from simp_agent.memory_store import MdMemoryStore, MemoryLog, delete_user_memory


@pytest.fixture
def log(tmp_path):
    lg = MemoryLog(tmp_path / "log.db")
    yield lg
    lg.close()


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


@pytest.mark.parametrize("bad", ["../x", "a/b", "core", "memory", "Diet", "ab\n", "", "x" * 61])
def test_bad_name_refused(store, bad):
    with pytest.raises(ValueError):
        store.write(bad, "c", "d", 3)
    assert not any(store.dir.glob("*.md")) if store.dir.exists() else True


@pytest.mark.parametrize("lvl", [0, 6, True])
def test_bad_level_refused(store, lvl):
    with pytest.raises(ValueError):
        store.write("k", "c", "d", lvl)


def test_content_masked_and_cut(tmp_path, log):
    s = MdMemoryStore(tmp_path, "u", "a", log, mask=lambda t: t.replace("sk-123", "***"))
    s.write("k", "x" * 497 + "sk-123 tail", "d sk-123", 3)  # secret straddles the cut
    f = s.read("k")
    assert "sk-" not in f["content"] + f["description"] and len(f["content"]) <= 500
    s.write("long", "c", "y" * 300, 3)
    assert len(s.read("long")["description"]) == 200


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
    assert ops(log, "delete")[0][1].endswith("---\nprevious content")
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


def test_non_utf8_file_skipped(store):
    store.write("good", "c", "d", 3)
    (store.dir / "bin.md").write_bytes(b"---\n\xff\xfe")
    assert [f["name"] for f in store.list()] == ["good"]


def test_broken_file_deletable_and_old_is_raw(store, log):
    store.write("good", "c", "d", 3)
    (store.dir / "bad.md").write_text("no frontmatter")
    assert store.delete("bad") is True and not (store.dir / "bad.md").exists()
    store.delete("good")
    old = dict(ops(log, "delete"))["good"]
    assert old.startswith("---\nname: good") and "level: 3" in old


def test_update_logs_previous_raw_text(store, log):
    store.write("k", "one", "d", 3)
    store.write("k", "two", "d", 3)
    assert "one" in ops(log, "update")[0][1] and "level: 3" in ops(log, "update")[0][1]


def test_search_matches_description_and_name(store):
    store.write("pet-cat", "has a tabby", "owns a feline", 3)
    assert [h["name"] for h in store.search("feline")] == ["pet-cat"]
    assert [h["name"] for h in store.search("pet-")] == ["pet-cat"]


def test_name_from_file_stem(store):
    store.write("k", "c", "d", 3)
    p = store.dir / "k.md"
    p.write_text(p.read_text().replace("name: k", "name: ../evil"))
    assert store.read("k")["name"] == "k"


@pytest.mark.parametrize("bad", ["", "..", ".", "a/b"])
def test_delete_user_memory_unsafe_id(tmp_path, log, bad):
    with pytest.raises(ValueError):
        delete_user_memory(tmp_path, log, bad)


def test_patch_keeps_provenance_and_other_fields(tmp_path, log):
    s = MdMemoryStore(tmp_path, "u", "a", log, session_id="s1")
    s.write("tea", "likes tea", "tea", 3)
    assert s.patch("tea", level=4)
    f = s.read("tea")
    assert f["level"] == 4 and f["content"] == "likes tea" and f["description"] == "tea" and f["provenance"] == ["s1"]
    assert s.patch("tea") and not s.patch("nope", level=2)


def test_patch_on_missing_is_false(store):
    assert store.patch("nope", content="x") is False


def test_agent_update_keeps_old_provenance(tmp_path, log):
    MdMemoryStore(tmp_path, "u", "a", log, session_id="s1").write("k", "c", "d", 3)
    s2 = MdMemoryStore(tmp_path, "u", "a", log, session_id="s2")
    s2.write("k", "c2", "d", 3)
    assert s2.read("k")["provenance"] == ["s1", "s2"]
    s2.write("k", "c3", "d", 3)
    assert s2.read("k")["provenance"] == ["s1", "s2"]
    s2.write("k", "c4", "d", 3, provenance=["z"])
    assert s2.read("k")["provenance"] == ["z", "s2"]
