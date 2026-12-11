"""present_files: finished files as cards; the system prompt tells the model to use it, with examples."""
from __future__ import annotations

import asyncio
import json

import pytest

from simp_agent.agent import ToolContext
from simp_agent.agent.env import LocalEnv
from simp_agent.coding import TOOLS, system_prompt
from simp_agent.coding.tools import present_files


def ctx(tmp_path):
    async def nop(_):
        pass
    return ToolContext(asyncio.Event(), LocalEnv(), str(tmp_path), nop)


async def test_shows_existing_files_with_size(tmp_path):
    (tmp_path / "tet.pptx").write_bytes(b"x" * 10)
    out = json.loads(await present_files({"paths": ["tet.pptx", "gone.xlsx"]}, ctx(tmp_path)))
    assert out["files"] == [{"path": str(tmp_path / "tet.pptx"), "name": "tet.pptx", "size": 10}]
    assert out["notes"] == ["Not shown: gone.xlsx does not exist"]


async def test_nothing_real_is_an_error(tmp_path):
    with pytest.raises(ValueError, match="gone.pptx does not exist"):
        await present_files({"paths": ["gone.pptx"]}, ctx(tmp_path))
    with pytest.raises(ValueError):
        await present_files({}, ctx(tmp_path))


def test_prompt_explains_it_with_examples_only_when_the_tool_is_there():
    p = system_prompt(TOOLS, "/work")
    assert "present_files" in p and 'present_files(paths=["/work/tet.pptx"])' in p
    assert "present_files" not in system_prompt([t for t in TOOLS if t.name != "present_files"], "/work")
