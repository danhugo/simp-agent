"""Code shared as-is by DockerSandbox (docker.py) and E2BSandbox (e2b.py)."""

from __future__ import annotations

import logging
import time

log = logging.getLogger("simp_server")

DENIED = ("Transport endpoint is not connected", "AccessDenied", "403 Forbidden")


def check_denied(box, out: str) -> None:
    if any(m in out for m in DENIED):
        left = box.creds_until - time.monotonic() if box.creds_until else None
        log.error("WORKSPACE MOUNT DENIED (s3fs 403 / dead mount) for user %s; credential expires in %s s",
                  box.user_id, None if left is None else round(left), extra={"user": box.user_id})
