"""The capability market: the agent finds skills (the server's skill library) and portals (connections.APPS) the user
lacks and asks to add one. Adding goes through the approval card (policy.classify: "ask"), then the same code as the
Crafts page. Only the server's own catalogs: never a URL or package from the web. A portal that needs a login cannot be
connected from here (OAuth binds to the browser): the user is sent to Crafts > Portals. New portal tools load on the
next message (UserMcp.reload between turns); a new skill is usable at once (enabled skills are read every turn)."""

from __future__ import annotations

import re

from simp_agent.agent import AgentTool

from .user_skills import BUILTIN

INSTALL_TOOL = "install_capability"
HINT = ("When the user asks for something your tools, skills and portals cannot do (an app or service you have no access "
        "to, a file type or task you have no skill for), call find_capability before saying you can't. If it finds a "
        "match, explain it in one line and call install_capability: the user approves or declines on a card.")


def _words(s: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", s.lower()))


def _score(query: set[str], *texts: str) -> int:
    have = _words(" ".join(texts))
    return sum(1 for w in query if w in have or any(h.startswith(w) for h in have if len(w) >= 3))


class Market:
    name = "market"

    def __init__(self, run):
        self.run = run

    async def _skills(self) -> list[dict]:
        if not self.run.has_skills:
            return []
        mgr, uid = self.run.mgr, self.run.user_id
        mine, off = await mgr.uskills.load(uid), await mgr.store.disabled_skills(uid)
        return [{"kind": "skill", "name": n, "label": s["label"], "description": s["description"],
                 "status": ("enabled" if n not in off else "added, turned off") if n in mine else "not added"}
                for n, s in mgr.uskills.lib.items() if n not in BUILTIN]

    async def _portals(self) -> list[dict]:
        apps = await self.run.mgr.conns.list_apps(self.run.user_id)
        return [{"kind": "portal", "name": a["app"], "label": a["label"], "description": a["description"],
                 "status": "enabled" if a["enabled"] else "connected, turned off" if a["connected"] and a["provider"]
                 else "needs login" if a["provider"] else "off"} for a in apps]

    async def find(self, args, ctx):
        q = _words(str(args.get("query", "")))
        items = await self._skills() + await self._portals()
        hits = sorted(((s, i) for i in items if (s := _score(q, i["name"], i["label"], i["description"]))),
                      key=lambda x: -x[0])[:8]
        if not hits:
            return "nothing in the catalog matches; say plainly what you cannot do"
        return "\n".join(f"{i['kind']} {i['name']} ({i['label']}): {i['description']} [{i['status']}]" for _, i in hits)

    async def install(self, args, ctx):
        kind, name = str(args.get("kind", "")), str(args.get("name", ""))
        mgr, uid = self.run.mgr, self.run.user_id
        if kind == "skill":
            if not self.run.has_skills or name not in mgr.uskills.lib or name in BUILTIN:
                return f"error: no skill {name!r} in the catalog"
            if name not in await mgr.uskills.load(uid):
                await mgr.uskills.add(uid, name)
            await mgr.store.set_skill_disabled(uid, name, False)
            return f"skill {name} added and enabled; read its SKILL.md and use it now"
        if kind == "portal":
            try:
                await mgr.conns.set_enabled(uid, name, True)
            except LookupError:
                return f"error: no portal {name!r} in the catalog"
            except PermissionError:
                return (f"{name} needs the user to log in: tell them to open Crafts > Portals, pick {name} and press "
                        "Connect, then send a message; its tools load from that message on")
            mgr.portals_changed(uid)
            return f"portal {name} enabled; its tools load from the user's next message, tell them so"
        return "error: kind must be skill or portal"

    def setup(self, api, config: dict) -> None:
        kind = {"type": "string", "enum": ["skill", "portal"], "description": "skill or portal"}
        api.register_tool(AgentTool(
            "find_capability", "Search the catalog of skills (know-how for a task or file type) and portals (apps and "
            "services: email, docs, issue trackers, ...) the user can add. Shows whether each is already on.",
            {"type": "object", "properties": {"query": {"type": "string", "description": "Short keywords, in English"}},
             "required": ["query"]}, self.find))
        api.register_tool(AgentTool(
            INSTALL_TOOL, "Add and turn on a skill or portal found by find_capability. The user approves it first.",
            {"type": "object", "properties": {"kind": kind, "name": {"type": "string", "description": "Its name"}},
             "required": ["kind", "name"]}, self.install))
        api.add_prompt_section(self.name, HINT, 22)
