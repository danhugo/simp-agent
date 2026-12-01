<div align="center">

<img src="docs/assets/mascot.svg" width="88" alt="Simp">

# Simp

Your own AI assistant — one that knows you, works the way you do, and feels like yours.

[![Tests](https://github.com/danhugo/simp-agent/actions/workflows/test.yml/badge.svg)](https://github.com/danhugo/simp-agent/actions/workflows/test.yml)
[![License](https://img.shields.io/badge/license-Apache%202.0-blue)](LICENSE)
[![Stars](https://img.shields.io/github/stars/danhugo/simp-agent?style=flat)](https://github.com/danhugo/simp-agent/stargazers)
[![Discord](https://img.shields.io/badge/Discord-Simp%20Camp-5865F2?logo=discord&logoColor=white)](https://discord.gg/7U56bpet9)

**[Join the waitlist at simpagent.app](https://simpagent.app)** · [Website](https://danhugo.github.io/simp-agent/) · [Quick start](#quick-start) · [How it works](#how-it-works) · [Self-host](#self-host) · [Contributing](CONTRIBUTING.md) · [Discord](https://discord.gg/7U56bpet9)

<br>

<a href="docs/assets/simp-film.mp4"><img src="docs/assets/simp-film.gif" width="820" alt="Simp plans a week, from the prompt to the Allow button"></a>

</div>

## What Simp does

- **You talk, it works.** Ask in plain words. Simp plans, writes and gets the task done.
- **Works with any tool.** Plug in MCP servers for the apps you use, and teach it skills for how you work.
- **Asks before anything big.** Big actions wait for your OK.
- **Feels like yours.** Give it a name, a way of talking and a look.
- **Shows how it's doing.** One look at its face tells you if it's thinking, waiting for you, done or stuck.
- **Remembers you.** What you tell it and what it learns from your tasks carry over to next time.

## See it work

Ask a question and get a chart. Hand it your photos and get a deck you can present. ([with sound](docs/assets/teaser-film.mp4))

<a href="docs/assets/teaser-film.mp4"><img src="docs/assets/teaser-film.gif" width="820" alt="Simp answers with a live chart, turns photos from Files into kyoto.pptx, opens the preview and presents the slides"></a>

## Make it yours

<a href="docs/assets/persona-film.mp4"><img src="docs/assets/persona-film.gif" width="720" alt="A grey Simp gets a name, a voice and a wizard outfit"></a>

## It remembers

<a href="docs/assets/memory-film.mp4"><img src="docs/assets/memory-film.gif" width="720" alt="Things you say become memories that connect into a globe"></a>

## Plug in any MCP, teach it any skill

<a href="docs/assets/crafts-film.mp4"><img src="docs/assets/crafts-film.gif" width="720" alt="MCP portals pour tools into Simp's bag, skill cards show how to use them, and Simp writes a skill of its own"></a>

## One look and you know how it's doing

<a href="docs/assets/moods-film.mp4"><img src="docs/assets/moods-film.gif" width="720" alt="Simp follows the pointer, thinks, asks, cheers, overheats, stops, then naps on the message box until you type"></a>

## Quick start

You need [uv](https://docs.astral.sh/uv/) and [pnpm](https://pnpm.io/installation). [Docker](https://docs.docker.com/get-docker/) is optional: with it, the agent runs its code in a container.

```sh
git clone https://github.com/danhugo/simp-agent && cd simp-agent && make setup
```

It asks for an Anthropic API key (press Enter to try a fake model with no key), then prints a link to open.
After the first run, start it again with `make dev`.

## How it works

```
 Browser (apps/web)  ──HTTP/SSE──▶  simp-server (apps/server)  ──▶  LLM provider
  React + Vite                        FastAPI, sessions, memory,       (Anthropic, OpenAI…)
                                      skills, MCP connections
                                              │
                                              ▼
                                      Sandbox per user  ◀──▶  Workspace files
                                      (Docker locally, E2B in prod)   (disk, S3 / R2)
```

| Folder | What lives there |
|---|---|
| [`packages/simp_agent`](packages/simp_agent) | The agent library: model providers, agent loop, tools, sessions, plugins (memory, MCP) |
| [`apps/server`](apps/server) | `simp-server`: HTTP API (`routes/`), sandboxes, workspace, skills library, admin CLI |
| [`apps/web`](apps/web) | The web app: chat, files, persona, memory, skills, admin |
| [`apps/cli`](apps/cli) | `simp`: the same agent in your terminal |
| [`evals`](evals) | Task suite to measure the agent end to end |
| [`deploy`](deploy) | Example production config (`settings.toml`, `.env`) |

The library is layered (`ai` ← `agent` ← `coding` ← `session` ← `plugins`), and a test keeps it that way.
More detail: [docs/operations.md](docs/operations.md#layout).

## Configuration

Everything that differs between machines lives in `~/.simp-server` (or `$SIMP_SERVER_HOME`), never in code:

- `settings.toml`: model profiles, sandbox, workspace storage, budgets, allowed emails
- `.env`: secrets (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `E2B_API_KEY`, `TAVILY_API_KEY`, `GOOGLE_CLIENT_ID`…)

See [deploy/settings.prod.example.toml](deploy/settings.prod.example.toml), [deploy/env.example](deploy/env.example)
and the full reference in [docs/operations.md](docs/operations.md).

## Self-host

Releases ship as Docker images on GHCR. On your server:

```sh
# put settings.toml and .env in /srv/simp, and DOMAIN=your.domain in .env next to docker-compose.yml
docker compose pull && docker compose up -d
```

Caddy serves the web app with HTTPS. Sign-in is Google only, for the emails you allow.
Sandbox, storage, backups and admin commands: [docs/operations.md](docs/operations.md).

## Contributing

Bug reports, ideas and pull requests are welcome. Start with [CONTRIBUTING.md](CONTRIBUTING.md), and come say hi in [Simp Camp on Discord](https://discord.gg/7U56bpet9).

## License

[Apache 2.0](LICENSE)
