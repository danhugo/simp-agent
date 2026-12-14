"""Account removal: by the user (Delete account) and, for now, automatically after signup.inactive_days of no activity.

Activity = the newest of: a sign-in (tokens.created), a chat change (sessions.updated), usage (LLM or sandbox), a points
grant. Admins (ADMIN_EMAILS) and invited users (allowed_emails) are never removed automatically."""

from __future__ import annotations

import asyncio
import logging
import shutil
import time

from . import admin

log = logging.getLogger("simp_server")
DAY = 86400


async def delete_everything(mgr, user_id: str) -> None:
    """Sessions and their sandboxes, connected apps (revoked at the provider), workspace files, memory, every row."""
    store = mgr.store
    for s in await store.list_sessions(user_id):
        try:
            await mgr.drop(s["id"], s["sandbox_ref"])
        except Exception as e:
            log.warning("delete account: drop %s failed: %s", s["id"], type(e).__name__)
    for c in await mgr.conns.list(user_id):
        try:
            await mgr.conns.delete(user_id, c["link_id"])
        except Exception as e:
            log.warning("delete account: revoke failed: %s", type(e).__name__)
    if mgr.uskills is not None:
        await mgr.uskills.store.wipe(user_id)
        mgr.uskills.catalogs.pop(user_id, None)
    mgr.tools_seen.pop(user_id, None)
    await asyncio.to_thread(shutil.rmtree, mgr.mem_root / user_id, True)
    await asyncio.to_thread(mgr.mem_log.delete_user, user_id)
    await store.delete_user(user_id)


async def reap_inactive(mgr, now: float | None = None) -> list[str]:
    """Delete accounts idle for signup.inactive_days (0 = off). Returns the deleted user ids."""
    days = admin.get_key(mgr.settings, "signup.inactive_days") or 0
    if days <= 0:
        return []
    keep = {e.lower() for e in mgr.settings.get("allowed_emails", [])} | mgr.admin_emails
    cutoff, gone = (now or time.time()) - days * DAY, []
    for u in await mgr.store.list_users():
        if (u["name"] or "").lower() in keep or "@" not in (u["name"] or ""):
            continue
        if (await mgr.store.last_active(u["id"])) < cutoff:
            await delete_everything(mgr, u["id"])
            log.info("inactive %g days: account deleted: %s", days, u["id"])
            gone.append(u["id"])
    return gone


async def reap_loop(mgr, every: float = 6 * 3600) -> None:
    while True:
        try:
            await reap_inactive(mgr)
        except Exception:
            log.exception("inactive account sweep failed")
        await asyncio.sleep(every)
