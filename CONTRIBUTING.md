# Contributing to Simp

Thanks for helping. This page gets you from clone to pull request.

## Set up

```sh
make setup   # first time: installs, writes ~/.simp-server, prints a login link
make dev     # after that: server on :8766 + web on http://127.0.0.1:5173
```

`make dev` uses a Docker sandbox when Docker is running, else runs tools on your machine.
Never point a local setup at E2B: it shares a key with production.

Optional services, each in its own terminal next to `make dev`:

| Command | What it starts |
|---|---|
| `make minio` / `make minio-stop` | Local S3 (MinIO) for `[workspace] store = "s3"` |
| `make google-mcp` | Gmail / Drive / Calendar MCP servers on 127.0.0.1:8101-8103 |

## Where things are

| You want to change… | Look in |
|---|---|
| The agent loop, tools, providers | `packages/simp_agent/src/simp_agent/` (`agent/`, `coding/`, `ai/providers/`) |
| An HTTP endpoint | `apps/server/src/simp_server/routes/` |
| Sandboxes (Docker, E2B) | `apps/server/src/simp_server/sandboxes/` |
| A built-in skill | `apps/server/skill_library/<name>/SKILL.md` |
| The server ↔ web protocol | `apps/server/src/simp_server/protocol.py` → `uv run python -m simp_server.gen_protocol` |
| A page in the web app | `apps/web/src/` (`Chat.tsx`, `Files.tsx`, `Persona.tsx`, `Memory.tsx`, `Admin.tsx`) |
| File viewers (code, sheets) | `apps/web/src/viewers/` |

## Test

```sh
uv run pytest -q packages/simp_agent/tests apps/server   # Python
cd apps/web && pnpm test && pnpm build                   # web unit tests + type check
make e2e                                                  # Playwright, optional
```

CI runs the first two on every pull request.

## Pull requests

- Branch from `master`; never push to it directly.
- Keep a PR to one change. Moving code and changing code go in separate PRs.
- UI text is English only, and a new page should look like its sibling pages.
- Merge only when CI is green.
- Each release tag (`v*`) gets a GitHub Release with short notes; the tag also deploys.
