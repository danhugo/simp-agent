import asyncio
import json
from pathlib import Path

from simp_agent.ai import Model
from simp_agent.memory_store import MdMemoryStore, MemoryLog
from simp_agent.plugins import Memory, build_plugins
from simp_agent.plugins.memory import MEM_NOTE
from simp_agent.session import AgentSession


def run_tool(s, tool_name, **args):
    tool = next(t for t in s.agent.tools if t.name == tool_name)
    return asyncio.run(tool.execute(args, None))


def started(plugin, **cfg):
    s = AgentSession(Model(), [], system_prompt="s", plugins=[plugin], plugin_config={"memory": cfg})
    asyncio.run(s.start())
    return s


def make(tmp_path):
    log = MemoryLog(tmp_path / "log.db")
    return MdMemoryStore(tmp_path, "u", "a", log), log


def test_tools_registered(tmp_path):
    store, log = make(tmp_path)
    s = started(Memory(store))
    names = {t.name for t in s.agent.tools if t.name.startswith("memory_")}
    assert names == {"memory_search", "memory_read", "memory_write", "memory_delete"}
    log.close()


def test_write_then_prompt_shows_line(tmp_path):
    store, log = make(tmp_path)
    s = started(Memory(store))
    assert run_tool(s, "memory_write", name="diet", content="Vegetarian", description="User is vegetarian", level=3) == "written"
    assert run_tool(s, "memory_write", name="diet", content="Vegan", description="User is vegan", level=3) == "updated"
    assert "User is vegan" in asyncio.run(s._build_prompt())
    assert "Vegan" in run_tool(s, "memory_read", name="diet")
    assert run_tool(s, "memory_read", name="nope") == "not found"
    assert json.loads(run_tool(s, "memory_search", pattern="vegan"))[0]["name"] == "diet"
    assert json.loads(run_tool(s, "memory_search", pattern="vegan", files_only=True))[0]["lines"] == []
    assert run_tool(s, "memory_delete", name="diet") == "deleted"
    assert run_tool(s, "memory_delete", name="diet") == "not found"
    log.close()


def test_bad_regex_returns_error(tmp_path):
    store, log = make(tmp_path)
    s = started(Memory(store))
    assert run_tool(s, "memory_search", pattern="(").startswith("error: bad pattern:")
    log.close()


def test_write_bad_name_returns_error(tmp_path):
    store, log = make(tmp_path)
    s = started(Memory(store))
    assert run_tool(s, "memory_write", name="../x", content="c", description="d", level=2).startswith("error:")
    assert run_tool(s, "memory_write", name="x", content="c", description="d", level=9).startswith("error:")
    log.close()


def test_prompt_contains_rules_and_mem_note(tmp_path):
    store, log = make(tmp_path)
    s = started(Memory(store))
    empty = asyncio.run(s._build_prompt())
    assert "# Memory" in empty and "<memory> is newer" in empty and MEM_NOTE not in empty
    run_tool(s, "memory_write", name="a", content="c", description="d", level=2)
    full = asyncio.run(s._build_prompt())
    assert MEM_NOTE in full and "<memory>" in full
    log.close()


def test_cli_default_store(tmp_path):
    (p,) = build_plugins(["memory"])
    s = started(p, dir=str(tmp_path), agent="bot")
    assert run_tool(s, "memory_write", name="a", content="c", description="d", level=1) == "written"
    assert (tmp_path / "local" / "bot" / "a.md").exists() and (tmp_path / "log.db").exists()
