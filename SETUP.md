# Discord Rewind 2026 — Setup & Usage Guide

This tool exports all 2026 messages from a single Discord channel using an official **read-only Discord bot** and computes your 2026 Rewind statistics completely offline.

---

## 1. Create Your Discord Bot (2 minutes)

1. Go to the [Discord Developer Portal](https://discord.com/developers/applications) and click **New Application** (e.g., `Rewind 2026`).
2. In the left sidebar, open **Bot**:
   * Click **Reset Token** and copy the token somewhere safe — this becomes `DISCORD_BOT_TOKEN` in `.env`.
   * Scroll down to **Privileged Gateway Intents** and enable **Message Content Intent** (recommended so your Rewind report can show text/meme captions and attachment links for top posts). Save changes.
3. In the left sidebar, open **OAuth2 → URL Generator**:
   * Under **Scopes**, check **`bot`**.
   * Under **Bot Permissions**, check **only** these two read-only permissions:
     * **View Channels**
     * **Read Message History**
     *(This gives permission integer `66560` — the bot cannot send, edit, or delete anything.)*
4. Copy the generated URL at the bottom, open it in your browser, and invite the bot to **your test server**.

---

## 2. Get Your Target Channel ID

1. In the Discord app, open **User Settings → Advanced** and enable **Developer Mode**.
2. Right-click the channel you want to analyze (e.g. `#memes`) and click **Copy Channel ID**.

---

## 3. Configure `.env`

Copy `.env.example` to `.env` and fill in your values:

```bash
cp .env.example .env
```

Edit `.env`:

```env
DISCORD_BOT_TOKEN=your_actual_bot_token
CHANNEL_ID=123456789012345678
TARGET_EMOJI=😂
TIMEZONE=Asia/Kolkata
YEAR=2026
```

### How to specify `TARGET_EMOJI`
* **Standard Unicode emoji:** paste the emoji directly, e.g. `😂` or `🔥`.
* **Custom server emoji:** enter either its name (e.g. `pepelaugh`), `:pepelaugh:`, `<:pepelaugh:1234567890>`, or its numeric emoji ID (`1234567890`).

---

## 4. Run the Two-Stage Pipeline

### Stage 1: Fetch 2026 messages from Discord
```bash
uv run python fetch.py
```
This connects with your bot token, reads all 2026 messages (plus any public threads inside that channel), and writes a local snapshot to `data/messages_2026.json`.

Optional flags:
* `--channel-id <id>` — override `CHANNEL_ID` from `.env`
* `--year 2026` — override `YEAR`
* `--all-time` — fetch the entire channel history across all years (saves to `data/messages_all.json`)
* `--resume` — resume or top up an existing JSON file by fetching only newer messages
* `--timezone Asia/Kolkata` — override `TIMEZONE`
* `--no-threads` — skip child/archived threads if you only want top-level channel messages
* `--no-content-intent` — fetch reactions and authors without Message Content Intent
* `--output data/custom.json` — custom output path

### Stage 2: Generate the Rewind Report (100% Offline)
```bash
uv run python analyze.py
```
You can re-run `analyze.py` as many times as you want with different emojis or thresholds without touching the Discord API again:

```bash
# Analyze a different emoji
uv run python analyze.py --emoji "💀"

# Default Markdown output to media & link posts only (HTML always includes a top toggle for both)
uv run python analyze.py --media-only

# Download reacted post images/avatars locally into data/media/ so Discord CDN URLs never expire
uv run python analyze.py --cache-media

# Include bot accounts (excluded by default)
uv run python analyze.py --include-bots
```

Outputs generated in `data/`:
* `data/rewind_2026.md` — Markdown report ready to paste into Discord
* `data/rewind_2026.html` — Interactive visual Rewind dashboard (open in any browser)

---

## 5. Moving to Your Community Server Later

Because you're not the admin of your community server, share this repo and the `66560` read-only invite link with a server admin:
* The bot only requests **View Channels** and **Read Message History**.
* The admin can even restrict the bot's role so it only has access to `#memes`, and kick the bot immediately after `fetch.py` finishes.
* Never use your personal user account token to scrape messages — that violates Discord's Terms of Service.
