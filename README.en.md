<div align="center">

<img src="web/public/syvrio.svg" alt="Syvrio logo" width="112" />

# Syvrio

**Transparent, governable personal AI memory and chat.**

Separate what you said from what AI guessed. Distinguish mistakes from life changes. Roll back memory when you undo a turn. Never mutate facts behind your back.

[![test](https://github.com/Shardkiht/syvrio/actions/workflows/test.yml/badge.svg)](https://github.com/Shardkiht/syvrio/actions/workflows/test.yml)
[![PyPI](https://img.shields.io/pypi/v/syvrio)](https://pypi.org/project/syvrio/)
![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)
![License](https://img.shields.io/badge/License-MIT-green)

[中文](README.md) | **English**

</div>

Most AI memory systems are black boxes: facts are silently written in the background, mistakes have no source trail, newer preferences overwrite history, undoing a chat leaves dirty entries behind, and background cleanups drift over time. Syvrio brings **version control, transactional consistency, and human review gates** to personal AI memory and chat — so what the AI remembers, where it came from, how it evolved, and how many tokens it spent stay transparent and under your control.

![Syvrio Web remembers an unsweetened hot drink preference and recommends roasted barley tea in a new session](docs/assets/syvrio-demo.gif)

Recorded from the Web client using a synthetic vault and local playback. The second session only asks "What should I order?", and Syvrio calls `recall` to surface the preference saved in the first session. [View the recall screenshot](docs/assets/syvrio-demo.png).

## What makes Syvrio different

| Common failure mode | Typical AI memory / chat tools | How Syvrio handles it |
| --- | --- | --- |
| **Black-box writes & mixed truth** | Stated facts and model guesses sit in one flat store; bad inferences pollute long-term memory | **Four-layer separation** (Formal Facts / Pending Candidates / Model Inferences / Profile); distillation, Dream, and conflict scans only stage suggestions into **Inbox** — never silently mutating facts |
| **Errors vs. real changes** | New facts overwrite old ones, erasing history; vague dates are often fabricated into exact days | Separates **`correct` (it was wrong)** from **`transition` (things changed)**: corrections keep the same ID with full version history, while transitions link `supersedes` evolution chains and preserve original date precision plus location/emotion context |
| **Chat and memory out of sync** | Undoing or editing a message only changes the transcript; already-saved memory stays dirty | **`/undo` and in-place edit/resend roll back that turn's memory changes too** (via `undo_effects` and audit conflict checks), respecting active background snapshots |
| **Drifting background maintenance** | Periodic jobs read and overwrite live data concurrently; crashes lose progress | **Dream** and **Maintenance** each pin a fixed `evidence_commit` read snapshot and checkpoint per batch; approving any suggestion re-checks both sides with optimistic locking |
| **Fragile chat & siloed clients** | Refreshing drops the stream; retries duplicate messages; you cannot steer mid-tool; clients fight over files | One resident backend serves **Web, TUI, CLI, and MCP**: parallel sessions, reconnectable streams with idempotent receipts, and mid-turn `Ctrl+Enter` insertion even while tools are running |

## Core capabilities

- **End-to-end transparency & governance**
  - **Memory governance**: In Web, **Documents** provides hybrid semantic search, per-memory detail views, full `memory_versions` history, bidirectional `supersedes` evolution chains, source message previews & jump-back (including read-only access for archived chats), inline context editing (time/location/emotion), and manual deprecation; **Inbox** unifies review for pending Facts, Inferences, and duplicate/conflict Maintenance suggestions.
  - **Cost & routing transparency**: LLM token usage is persisted across chat, compaction, and every background job and broken down in **Settings → Usage** by total, provider, model, and source (`today` / `month` / `all`); web search routing order, quotas, pauses, and fallbacks are surfaced honestly.
- **Separate "it was wrong" from "things changed"**
  - `correct` revises an entry under its original ID while keeping every revision; `transition` chains old and new facts via `supersedes` so historically true facts stay intact with validity bounds; `deprecate` retires entries from recall.
  - Dates preserve their original year / month / day precision without inventing missing parts; every inference records the exact evidence commit it was derived from, so you can compare it against later edits.
- **Transactional, unbreakable conversation controls**
  - Different sessions stream in parallel while turns in the same session queue in order. Submissions carry idempotent receipts; disconnecting never cancels a running turn, and reloading resumes by event sequence.
  - Press `Ctrl+Enter` during generation or while a batch of tools is executing to queue an inline follow-up seamlessly for the next model step; includes a live context meter with auto-compaction, `/undo` rollback with memory undo, in-place edit/resend, and up to 8 local attachments per message (document parsing and image preview).
- **Honest multi-source web search routing**
  - Defaults to local `open-websearch` and supports Zhihu, AnySearch, Parallel MCP, self-hosted SearXNG, Tavily, Exa, and You.com, adapting natural-language vs. keyword query styles per provider.
  - No black-box relevance re-ranking: supports ordered fallback, round-robin interleaving, and **`compare` two-source cross-checking** (identical URLs do not count as independent evidence). Quotas, empty results, and incomplete cross-checks are reported honestly, and fetched pages are kept strictly separate from instructions.
- **One resident backend & zero lock-in data ownership**
  - Web, TUI, CLI, and MCP connect to a single lease-holding resident backend so clients never corrupt or lock each other out; supports a customizable Soul persona.
  - Source-of-truth state lives in `syvrio.sqlite3` plus SHA-256 deduplicated attachment blobs, physically separated from rebuildable caches (vectors, search cache, parsed documents). Includes scheduled online `.zip` backups with SHA-256 manifests and SQLite integrity/foreign-key checks, `syvrio backup` / `syvrio restore` portability between host and Docker, and one-click readable Markdown export for both sessions and Documents.

## Quick start

### Local (source / PyPI)

With Python 3.12+, uv, and Git installed, run from the repository root:

```sh
uv sync --frozen
uv run syvrio setup
uv run syvrio chat
```

Start the private Web client (running from source requires Node.js and Corepack; PyPI wheels bundle built static assets so `syvrio web` works out of the box):

```sh
uv run python scripts/build_web.py
uv run syvrio web
```

- Default URL: `http://127.0.0.1:8746/` (override with `SYVRIO_WEB_PORT`; frontend dev server runs on Vite at `http://127.0.0.1:7987/`).
- Web, TUI, CLI, and MCP share one resident backend; manage it with `syvrio backend status|start|stop`.
- For temporary authenticated sharing over ngrok v3, run `syvrio web share --domain <domain> --github-id <numeric-id>` (includes multi-region latency probing and blue-green zero-downtime route acceleration in **Settings → Remote**). See the [Web client guide](docs/web.md) for Tailscale, systemd, and managed updates.

### Docker Compose

```sh
docker compose -f docker/compose.yml up -d --build
```

No pre-written config file required — open the Web UI and configure providers and models through the built-in setup flow. See [Docker deployment](docs/docker.md) for named volumes, AES-GCM encrypted credentials, `TZ` configuration, and manual upgrades.

### MCP integration (share the same memory vault with other AI clients)

Add Syvrio to any stdio MCP client:

```json
{
  "mcpServers": {
    "syvrio": { "command": "syvrio", "args": ["serve"] }
  }
}
```

MCP exposes recall, topic reading, memory mutations, review actions, and web search backed by the same resident backend and Vault.

## Configuration & common commands

<details>
<summary>View config layout, CLI commands, and in-chat slash commands</summary>

Static deployment configs live under `~/syvrio/config/` (entry `service.toml`; override with `--config` or `SYVRIO_CONFIG` using a directory or file path). Frequently changed UI settings live in the Vault database `settings` table (details in [Configuration & credentials](docs/configuration.md)):

| Location | Scope |
| --- | --- |
| `service.toml` | Vault, Runtime, scheduled `[backup]`, and managed `[update]` |
| `memory.toml` | Retrieval & embeddings, auto-recall, distillation, maintenance, and Dream |
| `search.toml` | Static web search daemon, SearXNG endpoint, engines, timeouts, and budgets |
| Vault `settings` table | Active model & endpoints (`llm`), context & tool budgets (`chat`), search toggle & provider order (`search_routing`), sharing (`web_share`) |

Common CLI commands (run `syvrio --help` for the full reference):

```sh
syvrio memorize "I prefer unsweetened hot drinks" --topic preferences
syvrio recall "drink preferences"
syvrio import ./notes                            # Preview extracted entries; add --apply to save
syvrio pending                                   # Inspect pending review items
syvrio maintenance status                        # Memory maintenance status (run to scan)
syvrio dream status                              # Dream profile & inference status
syvrio export documents --scope all -o docs.md   # Export memories & profile as readable Markdown
syvrio export session <id> -o chat.md            # Export a single session as readable Markdown
syvrio backup                                    # Create an online .zip DB snapshot (pass DEST for full copy)
syvrio update                                    # Check and install PyPI releases
```

Common in-chat slash commands: `/new`, `/sessions`, `/rename`, `/model`, `/think`, `/context`, `/compact`, `/undo`, `/import`, `/topics`, `/pending`, `/inferences`, `/profile`, `/dream`, `/backup`, `/update`, `/help`.

</details>

## Documentation

| Guide | Topics |
| --- | --- |
| [Product & roadmap](docs/product.md) | Positioning, user scenarios, acceptance criteria, and roadmap |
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
