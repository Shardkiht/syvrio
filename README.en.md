<div align="center">

<img src="web/public/syvrio.svg" alt="Syvrio logo" width="112" />

# Syvrio

**So your next conversation still remembers you.**

Save facts, preferences and plans from daily chats in a local SQLite memory vault — reviewable, traceable and reversible. Works via terminal TUI, private Web app and MCP.

[![test](https://github.com/Shardkiht/syvrio/actions/workflows/test.yml/badge.svg)](https://github.com/Shardkiht/syvrio/actions/workflows/test.yml)
[![PyPI](https://img.shields.io/pypi/v/syvrio)](https://pypi.org/project/syvrio/)
![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)
![License](https://img.shields.io/badge/License-MIT-green)

[中文](README.md) | **English**

</div>

You should not have to repeat your preferences and plans in every new chat: tell Syvrio "I prefer unsweetened hot drinks", ask in another session, and it recalls the saved fact from your local vault. Inspect memories in the topic browser, and correct or deprecate entries from any client.

![Syvrio Web remembers an unsweetened hot drink preference and recommends roasted barley tea in a new session](docs/assets/syvrio-demo.gif)

Recorded from the Web client using a synthetic vault and local playback. The second session only asks "What should I order?", and Syvrio calls `recall` to surface the preference saved in the first session. [View the recall screenshot](docs/assets/syvrio-demo.png).

## Quick start

With Python 3.12+, uv and Git installed, run from the repository root:

```sh
uv sync --frozen
uv run syvrio setup
uv run syvrio chat
```

Start the Web client (running from source requires Node.js and Corepack; PyPI wheels bundle the built assets so `syvrio web` works directly):

```sh
uv run python scripts/build_web.py
uv run syvrio web
```

- Default URL: `http://127.0.0.1:8746/` (override with `SYVRIO_WEB_PORT`; frontend dev server runs on Vite at `http://127.0.0.1:7987/`).
- Web, TUI, CLI and MCP share one resident backend; manage it with `syvrio backend status|start|stop`.
- For temporary authenticated sharing over ngrok v3, run `syvrio web share --domain <domain> --github-id <numeric-id>`. See the [Web client guide](docs/web.md) for Tailscale, systemd and self-updates.
- Optional Docker deployment: `docker compose -f docker/compose.yml up -d --build`, then configure providers and models in Web. See [Docker deployment](docs/docker.md) for persistent data, encrypted credentials and manual upgrades.

## Key capabilities

- **Cross-session memory & review**: Formal facts live in local SQLite with source links, revision history and preserved date precision (`memorize`, `recall`, `correct`, `transition`, `deprecate`). In Web, **Documents** browses topics, all memories, profiles, inferences and Soul persona, while **Inbox** unifies pending Facts, Inferences and Maintenance suggestions with background distillation, Dream and duplicate/conflict scans.
- **Concurrent sessions & control**: Different sessions stream in parallel while messages in the same session queue in order. Supports sidebar search, pinning frequent chats, archiving with confirmed permanent delete, context usage meter and auto-compaction, `/undo` rollback and in-place edit/resend.
- **Attachments & web search**: Attach up to 8 local files per message (20 MiB each, 40 MiB total), with document parsing (optional `documents` extra) and image preview. Web search defaults to local `open-websearch` and also supports Zhihu, AnySearch, Parallel MCP, self-hosted SearXNG, Tavily, Exa and You.com — see [Configuration & web search](docs/configuration.md#联网搜索与网页抓取).
- **Local-first storage & backup**: Primary state lives in `~/syvrio/vault/syvrio.sqlite3` (memories, sessions, profile, inferences, Soul persona and dynamic `settings`), uploaded files deduplicate by SHA-256, and rebuildable caches live under `~/syvrio/runtime/cache/`. API keys are stored in the OS credential store (or `systemd-creds` under `~/syvrio/credentials/` on Linux/WSL without a keyring). Supports scheduled `.zip` snapshots under `~/syvrio/backups/` and `syvrio backup` / `syvrio restore` — see [Architecture & storage](docs/architecture.md#存储与恢复).

## Configuration & common commands

Static deployment configs live under `~/syvrio/config/` (entry `service.toml`; override with `--config` or `SYVRIO_CONFIG` using either a directory or file path). Frequently changed UI settings live in the Vault database `settings` table (details in [Configuration & credentials](docs/configuration.md)):

| Location | Scope |
| --- | --- |
| `service.toml` | Vault, Runtime, scheduled `[backup]` and managed `[update]` |
| `memory.toml` | Retrieval & embeddings, auto-recall, distillation, maintenance and Dream |
| `search.toml` | Static web search daemon, SearXNG endpoint, engines, timeouts and budgets |
| Vault `settings` table | Active model & endpoints (`llm`), context & tool budgets (`chat`), search toggle & provider order (`search_routing`), sharing (`web_share`) |

Common CLI commands (run `syvrio --help` for the full reference):

```sh
syvrio memorize "I prefer unsweetened hot drinks" --topic preferences
syvrio recall "drink preferences"
syvrio import ./notes          # Preview extracted entries; add --apply to save
syvrio pending                 # Inspect pending review items
syvrio maintenance status      # Memory maintenance status (run to scan)
syvrio dream status            # Dream profile & inference status
syvrio backup                  # Create an online .zip DB snapshot (pass DEST for full offline copy)
syvrio update                  # Check and install PyPI releases
```

Common in-chat slash commands: `/new`, `/sessions`, `/rename`, `/model`, `/think`, `/context`, `/compact`, `/undo`, `/import`, `/topics`, `/pending`, `/inferences`, `/profile`, `/dream`, `/backup`, `/update`, `/help`.

### MCP integration

Add Syvrio to any stdio MCP client:

```json
{
  "mcpServers": {
    "syvrio": { "command": "syvrio", "args": ["serve"] }
  }
}
```

MCP exposes recall, topic reading, memory mutations, review actions and web search backed by the same resident backend and Vault.

## Documentation

| Guide | Topics |
| --- | --- |
| [Web client guide](docs/web.md) | Web UX, REST/SSE API, shortcuts, Tailscale/ngrok deployment & updates |
| [Docker deployment](docs/docker.md) | Image, Compose, volumes, encrypted credentials, health checks, backups & manual upgrades |
| [Configuration, search & credentials](docs/configuration.md) | Config layout, providers & keyring/systemd-creds, web search & fetch, background limits, backups & Soul, legacy migration |
| [Architecture & storage](docs/architecture.md) | Modular monolith layers, dependency boundaries, scheduling, SQLite layout & backup/restore, lifecycles |
| [Testing & fast local runs](docs/testing.md) | Test tiers, required gates & fast local iteration tips |
| [Offline evaluations](evals/README.md) | Local memory retrieval & web search aggregation benchmarks |

## Development & verification

```sh
uv sync --frozen                 # Add --extra local-embed for local embeddings
uv run ruff check src tests scripts evals
uv run pytest
```

Contributor rules live in [AGENTS.md](AGENTS.md); the full doc index is in [docs/README.md](docs/README.md).
