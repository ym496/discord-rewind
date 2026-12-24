# Discord Rewind

A stupid bot I created to figure out who got the most reactions on their shitposting posts over the span of a year among my online friends.

It exports a single Discord channel's message history using a **read-only bot** and generates a Markdown summary plus a standalone interactive HTML dashboard — completely offline after fetching.

<img src="https://i.ibb.co/fdq60XXK/Screenshot-From-2026-12-24-21-40-13.png" alt="Discord Rewind Dashboard" width="700" />

## How It Works

```text
Discord Channel
      │
      ▼
  fetch.py ──► data/messages_<year>.json   (Stage 1: read-only export)
                      │
                      ▼
                 analyze.py                (Stage 2: offline analysis)
                 ├──► data/rewind_<year>.md
                 └──► data/rewind_<year>.html
```

1. **Fetch (`fetch.py`):** Connects with a minimal read-only Discord bot (`View Channels` + `Read Message History`), reads messages for the configured year (including threads and forwarded message snapshots), and saves a local JSON snapshot to `data/`. Supports incremental `--resume` with periodic checkpoints and `--all-time` for full history.
2. **Analyze (`analyze.py`):** Reads the exported JSON locally with zero Discord API calls. Computes per-user reaction stats for a chosen emoji (Unicode or custom server emoji), splits **All Posts** vs. **Media & Links**, and generates:
   - `data/rewind_<year>.md` — pasteable Markdown summary
   - `data/rewind_<year>.html` — interactive dark-mode dashboard with:
     - Monthly posts & reactions chart and switchable top-contributors bar chart
     - Paginated, searchable, sortable user leaderboard (`Posts`, target reactions, `Total Reactions (All Emojis)`, reactions/post, posts/reaction)
     - Per-user modal with **Top Posts** and **Post Breakdown** (exact count of posts at each reaction tier, plus all emojis received)
     - Discord-style embedded post feed with inline images/videos, reaction pills, custom emoji icons, and `Open in Discord` links

## Quick Start

Create a Discord bot with `View Channels` + `Read Message History` permissions (permission integer `66560`) and enable Message Content Intent.

```bash
cp .env.example .env      # Add DISCORD_BOT_TOKEN, CHANNEL_ID, TARGET_EMOJI
uv sync
uv run python fetch.py    # Export messages -> data/messages_<year>.json
uv run python analyze.py  # Generate reports -> data/rewind_<year>.{md,html}
```

### Useful Flags

```bash
uv run python fetch.py --all-time          # Export full channel history
uv run python fetch.py --resume            # Fetch only newer messages
uv run python analyze.py --emoji "💀"      # Re-run offline for another emoji
uv run python analyze.py --cache-media     # Save images/avatars locally in data/media/
```

## Tests

```bash
uv run pytest
```
