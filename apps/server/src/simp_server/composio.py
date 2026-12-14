"""Portals through Composio (composio.dev): it holds each user's OAuth tokens for many apps (Facebook, Slack, ...) and
serves their tools over MCP. We keep only the user's connected account id (encrypted, as the link's "token").

Per toolkit, once (cached in <data_dir>/composio.json): a Composio-managed auth config and a custom MCP server that
allows only the toolkit's "important" tools (at most MAX_TOOLS, so big toolkits don't flood the model).
Per user: the MCP URL is that server's URL with ?user_id=<our user id>; the API key goes in the x-api-key header.
Connect: POST connected_accounts/link -> Composio's own login page -> back to our callback -> status ACTIVE -> saved.
COMPOSIO_API_KEY in .env; without it the Composio portals are hidden."""

from __future__ import annotations

import asyncio
import json
import logging
import urllib.parse
from pathlib import Path

log = logging.getLogger("simp_server")

API = "https://backend.composio.dev/api/v3.1"
MAX_TOOLS = 30
# app name (also the MCP server name) -> (Composio toolkit slug, label, description)
TOOLKITS = {
    # social
    "facebook": ("facebook", "Facebook", "Your Facebook Pages: posts, comments and Page messages (not personal profiles or Messenger)."),
    "instagram": ("instagram", "Instagram", "Instagram Business or Creator accounts: posts, comments and DMs."),
    "linkedin": ("linkedin", "LinkedIn", "Post on LinkedIn and read your profile and company pages."),
    "reddit": ("reddit", "Reddit", "Search, read and post on Reddit."),
    "youtube": ("youtube", "YouTube", "Search videos, read channels and playlists, manage your uploads."),
    "pinterest": ("pinterest", "Pinterest", "Boards and pins on Pinterest."),
    "whatsapp": ("whatsapp", "WhatsApp Business", "WhatsApp Business API (not personal WhatsApp)."),
    # chat and meetings
    "slack": ("slack", "Slack", "Read and send Slack messages, channels and threads."),
    "teams": ("microsoft_teams", "Microsoft Teams", "Teams chats, channels and meetings."),
    "discord": ("discord", "Discord", "Your Discord servers, channels and messages."),
    "zoom": ("zoom", "Zoom", "Schedule and look up Zoom meetings and recordings."),
    # Google (Composio's verified Google app, so ours asks Google for sign-in only); names kept from our old direct apps
    "gmail": ("gmail", "Gmail", "Search, read, label, draft and send email."),
    "calendar": ("googlecalendar", "Google Calendar", "See and manage calendar events."),
    "drive": ("googledrive", "Google Drive", "Find, read and create files in Drive."),
    "sheets": ("googlesheets", "Google Sheets", "Read and edit spreadsheets."),
    "docs": ("googledocs", "Google Docs", "Read, write and edit documents."),
    # email and scheduling
    "outlook": ("outlook", "Outlook", "Outlook mail, calendar and contacts."),
    "calendly": ("calendly", "Calendly", "Calendly event types, bookings and links."),
    # design
    "figma": ("figma", "Figma", "Read Figma files, frames, comments and components."),
    "miro": ("miro", "Miro", "Miro boards, sticky notes, shapes and frames."),
    # work and tasks
    "asana": ("asana", "Asana", "Asana projects, tasks and comments."),
    "trello": ("trello", "Trello", "Trello boards, lists and cards."),
    "clickup": ("clickup", "ClickUp", "ClickUp spaces, lists and tasks."),
    "monday": ("monday", "monday.com", "monday.com boards, items and updates."),
    "todoist": ("todoist", "Todoist", "Todoist projects and tasks."),
    "airtable": ("airtable", "Airtable", "Airtable bases, tables and records."),
    # CRM and support
    "hubspot": ("hubspot", "HubSpot", "HubSpot contacts, companies, deals and emails."),
    "salesforce": ("salesforce", "Salesforce", "Salesforce accounts, contacts, leads and opportunities."),
    "pipedrive": ("pipedrive", "Pipedrive", "Pipedrive deals, people and activities."),
    "zendesk": ("zendesk", "Zendesk", "Zendesk tickets, users and comments."),
    "intercom": ("intercom", "Intercom", "Intercom conversations and contacts."),
    # files
    "dropbox": ("dropbox", "Dropbox", "Find, read and upload Dropbox files."),
    "onedrive": ("one_drive", "OneDrive", "Find, read and upload OneDrive files."),
    "box": ("box", "Box", "Find, read and upload Box files."),
    # payments and marketing
    "stripe": ("stripe", "Stripe", "Stripe customers, payments, invoices and subscriptions."),
    "mailchimp": ("mailchimp", "Mailchimp", "Mailchimp audiences, campaigns and reports."),
    "analytics": ("google_analytics", "Google Analytics", "Google Analytics reports: traffic, users, events."),
}


# Crafts > Portals groups (connections.CATEGORIES)
CATEGORY = {
    "gmail": "Google",
    "calendar": "Google",
    "drive": "Google",
    "sheets": "Google",
    "docs": "Google",
    "facebook": "Social media",
    "instagram": "Social media",
    "linkedin": "Social media",
    "reddit": "Social media",
    "youtube": "Social media",
    "pinterest": "Social media",
    "whatsapp": "Chat & meetings",
    "slack": "Chat & meetings",
    "teams": "Chat & meetings",
    "discord": "Chat & meetings",
    "zoom": "Chat & meetings",
    "outlook": "Email & calendar",
    "calendly": "Email & calendar",
    "figma": "Design",
    "miro": "Design",
    "asana": "Projects & tasks",
    "trello": "Projects & tasks",
    "clickup": "Projects & tasks",
    "monday": "Projects & tasks",
    "todoist": "Projects & tasks",
    "airtable": "Projects & tasks",
    "hubspot": "Sales & support",
    "salesforce": "Sales & support",
    "pipedrive": "Sales & support",
    "zendesk": "Sales & support",
    "intercom": "Sales & support",
    "dropbox": "Files",
    "onedrive": "Files",
    "box": "Files",
    "stripe": "Payments & marketing",
    "mailchimp": "Payments & marketing",
    "analytics": "Payments & marketing"}


def apps() -> dict:
    """connections.APPS entries: provider = the app itself (one login per app), kind composio."""
    return {n: {"label": lab, "description": d, "icon": n, "provider": n, "url": "", "toolkit": slug,
                "logo": f"https://logos.composio.dev/api/{slug}", "category": CATEGORY.get(n, "Other")}
            for n, (slug, lab, d) in TOOLKITS.items()}


def providers() -> dict:
    return {n: {"kind": "composio", "label": lab, "toolkit": slug} for n, (slug, lab, _) in TOOLKITS.items()}


class Composio:
    def __init__(self, key: str, http, data_dir: str):
        self.key, self.http = key, http
        self.file = Path(data_dir) / "composio.json"  # toolkit -> {auth_config, server, url}
        self.cache: dict[str, dict] = json.loads(self.file.read_text()) if self.file.exists() else dict()
        self.lock = asyncio.Lock()

    @property
    def h(self) -> dict:
        return {"x-api-key": self.key}

    async def _call(self, method: str, path: str, **kw) -> dict:
        r = await self.http.request(method, f"{API}{path}", headers=self.h, **kw)
        if r.status_code >= 400:
            raise RuntimeError(f"Composio {method} {path.split('?')[0]}: HTTP {r.status_code}")
        return r.json() if r.content else dict()

    async def _setup(self, slug: str) -> dict:
        """The toolkit's auth config and MCP server, made once."""
        async with self.lock:
            if (c := self.cache.get(slug)) and c.get("url"):
                return c
            c = dict(self.cache.get(slug) or dict())
            if not c.get("auth_config"):
                found = await self._call("GET", f"/auth_configs?toolkit_slug={slug}")
                mine = [i for i in found.get("items", []) if i.get("is_composio_managed")]
                if mine:
                    c["auth_config"] = mine[0]["id"]
                else:
                    r = await self._call("POST", "/auth_configs", json={"toolkit": {"slug": slug},
                                                                       "auth_config": {"type": "use_composio_managed_auth"}})
                    c["auth_config"] = r["auth_config"]["id"]
            tools = await self._call("GET", f"/tools?toolkit_slug={slug}&important=true&limit={MAX_TOOLS}")
            allowed = [t["slug"] for t in tools.get("items", [])][:MAX_TOOLS]
            name = f"simp-{slug}"
            found = await self._call("GET", f"/mcp/servers?toolkits={slug}&limit=50")
            r = next((i for i in found.get("items", []) if i.get("name") == name), None)
            if r is None:
                r = await self._call("POST", "/mcp/servers/custom", json={
                    "name": name, "toolkits": [slug], "auth_config_ids": [c["auth_config"]],
                    "allowed_tools": allowed, "managed_auth_via_composio": True})
            else:  # made before (our cache was lost): same server, today's tools
                await self._call("PATCH", f"/mcp/{r['id']}", json={"allowed_tools": allowed})
            c["server"], c["url"] = r["id"], r["mcp_url"]
            self.cache[slug] = c
            self.file.write_text(json.dumps(self.cache, indent=1))
            return c

    async def link(self, user_id: str, slug: str, callback_url: str) -> str:
        """Composio's login page for this user and toolkit."""
        c = await self._setup(slug)
        r = await self._call("POST", "/connected_accounts/link", json={
            "auth_config_id": c["auth_config"], "user_id": user_id, "callback_url": callback_url})
        return r["redirect_url"]

    async def active(self, user_id: str, slug: str) -> str | None:
        """The user's newest ACTIVE connected account id for this toolkit."""
        q = urllib.parse.urlencode({"user_ids": user_id, "toolkit_slugs": slug, "statuses": "ACTIVE",
                                    "order_by": "created_at", "order_direction": "desc", "limit": 1})
        items = (await self._call("GET", f"/connected_accounts?{q}")).get("items", [])
        return items[0]["id"] if items else None

    async def delete(self, account_id: str) -> None:
        await self._call("DELETE", f"/connected_accounts/{urllib.parse.quote(account_id)}")

    async def server(self, user_id: str, slug: str) -> dict:
        """url + headers of the user's MCP server for this toolkit."""
        c = await self._setup(slug)
        return {"url": f"{c['url']}?{urllib.parse.urlencode({'user_id': user_id})}", "headers": self.h}
