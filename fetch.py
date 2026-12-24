"""Stage 1: Export a single Discord channel's 2026 message history to JSON."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import discord
from dotenv import load_dotenv


def year_bounds(year: int, tz_name: str) -> tuple[datetime, datetime]:
    """Return UTC (start, end) datetimes covering [Jan 1, Jan 1 next year) in tz_name."""
    tz = ZoneInfo(tz_name)
    start_local = datetime(year, 1, 1, 0, 0, 0, tzinfo=tz)
    end_local = datetime(year + 1, 1, 1, 0, 0, 0, tzinfo=tz)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def serialize_reaction(reaction: Any) -> dict[str, Any]:
    """Convert a discord.Reaction (or mock) into a JSON-serializable dict."""
    emoji = reaction.emoji
    if isinstance(emoji, str):
        emoji_name = emoji
        emoji_id = None
        is_custom = False
        animated = False
        emoji_key = emoji
    else:
        emoji_name = getattr(emoji, "name", None) or "unknown"
        raw_id = getattr(emoji, "id", None)
        emoji_id = str(raw_id) if raw_id is not None else None
        is_custom = emoji_id is not None
        animated = bool(getattr(emoji, "animated", False))
        emoji_key = f"{emoji_name}:{emoji_id}" if is_custom else emoji_name

    total_count = int(getattr(reaction, "count", 0))
    normal_count = int(getattr(reaction, "normal_count", total_count))
    burst_count = int(getattr(reaction, "burst_count", max(0, total_count - normal_count)))

    return {
        "emoji_name": emoji_name,
        "emoji_id": emoji_id,
        "emoji_key": emoji_key,
        "is_custom": is_custom,
        "animated": animated,
        "count": total_count,
        "normal_count": normal_count,
        "burst_count": burst_count,
    }


def _serialize_embeds(raw_embeds: list[Any]) -> list[dict[str, Any]]:
    embeds = []
    for emb in raw_embeds:
        emb_img = getattr(emb, "image", None)
        emb_thumb = getattr(emb, "thumbnail", None)
        emb_vid = getattr(emb, "video", None)
        emb_prov = getattr(emb, "provider", None)
        embeds.append(
            {
                "title": getattr(emb, "title", None),
                "description": getattr(emb, "description", None),
                "url": getattr(emb, "url", None),
                "image_url": getattr(emb_img, "url", None) if emb_img else None,
                "thumbnail_url": getattr(emb_thumb, "url", None) if emb_thumb else None,
                "video_url": getattr(emb_vid, "url", None) if emb_vid else None,
                "provider_name": getattr(emb_prov, "name", None) if emb_prov else None,
            }
        )
    return embeds


def _serialize_attachments(raw_attachments: list[Any]) -> list[dict[str, Any]]:
    return [
        {
            "filename": getattr(att, "filename", ""),
            "url": getattr(att, "url", ""),
            "content_type": getattr(att, "content_type", None),
        }
        for att in raw_attachments
    ]


def serialize_message(message: Any, thread_id: int | None = None) -> dict[str, Any]:
    """Convert a discord.Message (or mock) into a clean normalized dict."""
    author = message.author
    avatar = getattr(author, "display_avatar", None)
    avatar_url = str(avatar.url) if avatar is not None else None

    reply_to_message_id = None
    reply_to_author_id = None
    ref = getattr(message, "reference", None)
    if ref is not None and getattr(ref, "message_id", None) is not None:
        reply_to_message_id = str(ref.message_id)
        resolved = getattr(ref, "resolved", None)
        if resolved is not None and getattr(resolved, "author", None) is not None:
            reply_to_author_id = str(resolved.author.id)

    content = getattr(message, "content", "") or ""
    attachments = _serialize_attachments(getattr(message, "attachments", []))
    embeds = _serialize_embeds(getattr(message, "embeds", []))

    # Forwarded messages store their text/media inside message_snapshots.
    snapshots = getattr(message, "message_snapshots", None) or []
    is_forwarded = bool(snapshots)
    for snap in snapshots:
        snap_content = getattr(snap, "content", "") or ""
        if snap_content and not content:
            content = snap_content
        elif snap_content:
            content = f"{content}\n{snap_content}"
        attachments.extend(_serialize_attachments(getattr(snap, "attachments", [])))
        embeds.extend(_serialize_embeds(getattr(snap, "embeds", [])))

    created_at = message.created_at
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    else:
        created_at = created_at.astimezone(timezone.utc)

    return {
        "id": str(message.id),
        "channel_id": str(message.channel.id),
        "thread_id": str(thread_id) if thread_id is not None else None,
        "jump_url": getattr(message, "jump_url", ""),
        "created_at": created_at.isoformat(),
        "author": {
            "id": str(author.id),
            "username": getattr(author, "name", "unknown"),
            "display_name": getattr(author, "display_name", getattr(author, "name", "unknown")),
            "avatar_url": avatar_url,
            "is_bot": bool(getattr(author, "bot", False)),
        },
        "content": content,
        "is_forwarded": is_forwarded,
        "attachments": attachments,
        "embeds": embeds,
        "embeds_count": len(embeds),
        "mentions": [str(u.id) for u in getattr(message, "mentions", [])],
        "reply_to_message_id": reply_to_message_id,
        "reply_to_author_id": reply_to_author_id,
        "reactions": [serialize_reaction(r) for r in getattr(message, "reactions", [])],
        "pinned": bool(getattr(message, "pinned", False)),
    }


async def _collect_history(
    target: Any,
    after_obj: Any,
    end_utc: datetime | None,
    seen: dict[str, dict[str, Any]],
    thread_id: int | None = None,
    label: str = "channel",
    on_checkpoint: Any = None,
) -> int:
    """Fetch history from a messageable channel or thread within bounds."""
    added = 0
    history_kwargs: dict[str, Any] = {"limit": None}
    if after_obj is not None:
        history_kwargs["after"] = after_obj
        history_kwargs["oldest_first"] = True
    if end_utc is not None:
        history_kwargs["before"] = end_utc

    async for msg in target.history(**history_kwargs):
        msg_id = str(msg.id)
        if msg_id not in seen:
            seen[msg_id] = serialize_message(msg, thread_id=thread_id)
            added += 1
            if added % 500 == 0:
                print(f"  [{label}] fetched {added} messages (latest: {msg.created_at.date()})...")
            if on_checkpoint is not None and added % 2500 == 0:
                on_checkpoint(seen)
    return added


async def _collect_threads(
    channel: Any,
    start_utc: datetime | None,
    end_utc: datetime | None,
    seen: dict[str, dict[str, Any]],
) -> None:
    """Fetch active, public archived, and (if permitted) private archived threads."""
    threads: dict[int, discord.Thread] = {}
    for t in getattr(channel, "threads", []):
        threads[t.id] = t

    guild = getattr(channel, "guild", None)
    if guild is not None and hasattr(guild, "active_threads"):
        try:
            for t in await guild.active_threads():
                if t.parent_id == channel.id:
                    threads[t.id] = t
        except discord.Forbidden:
            pass

    if hasattr(channel, "archived_threads"):
        for private in (False, True):
            try:
                async for t in channel.archived_threads(limit=None, private=private):
                    if start_utc is not None and t.archive_timestamp is not None and t.archive_timestamp < start_utc:
                        continue
                    threads[t.id] = t
            except discord.Forbidden:
                if not private:
                    print("Warning: missing permission to list archived threads; skipping archived threads.")

    if threads:
        print(f"Scanning {len(threads)} thread(s) inside #{channel.name}...")
    for thread in threads.values():
        try:
            count = await _collect_history(
                thread,
                start_utc,
                end_utc,
                seen,
                thread_id=thread.id,
                label=f"thread:{thread.name}",
            )
            if count:
                print(f"  [thread:{thread.name}] +{count} messages")
        except discord.Forbidden:
            print(f"  Warning: cannot read thread '{thread.name}' (missing permissions).")


def _write_export_atomic(
    output_path: Path,
    seen: dict[str, dict[str, Any]],
    year: int,
    all_time: bool,
    tz_name: str,
    start_utc: datetime | None,
    end_utc: datetime | None,
    guild_id: str | None,
    guild_name: str,
    channel_id: int,
    channel_name: str,
) -> list[dict[str, Any]]:
    messages = sorted(seen.values(), key=lambda m: (m["created_at"], int(m["id"])))
    payload = {
        "metadata": {
            "year": "all" if all_time else year,
            "timezone": tz_name,
            "start_utc": start_utc.isoformat() if start_utc else None,
            "end_utc": end_utc.isoformat() if end_utc else None,
            "exported_at_utc": datetime.now(timezone.utc).isoformat(),
            "guild_id": guild_id,
            "guild_name": guild_name,
            "channel_id": str(channel_id),
            "channel_name": channel_name,
            "message_count": len(messages),
        },
        "messages": messages,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, output_path)
    return messages


async def export_channel(
    token: str,
    channel_id: int,
    year: int,
    tz_name: str,
    output_path: Path,
    include_threads: bool = True,
    use_message_content_intent: bool = True,
    all_time: bool = False,
    resume: bool = False,
) -> None:
    """Connect to Discord, export messages for the given year (or all time), and save JSON atomically."""
    start_utc, end_utc = (None, None) if all_time else year_bounds(year, tz_name)

    seen: dict[str, dict[str, Any]] = {}
    main_after_obj: Any = start_utc
    if resume and output_path.exists():
        existing = json.loads(output_path.read_text(encoding="utf-8"))
        for m in existing.get("messages", []):
            seen[str(m["id"])] = m
        top_level_ids = [int(m["id"]) for m in seen.values() if not m.get("thread_id")]
        if top_level_ids:
            main_after_obj = discord.Object(id=max(top_level_ids))
            print(f"Resuming with {len(seen)} existing messages (after ID {main_after_obj.id})...")

    intents = discord.Intents.default()
    intents.message_content = use_message_content_intent

    client = discord.Client(intents=intents)
    export_error: BaseException | None = None

    @client.event
    async def on_ready() -> None:
        nonlocal export_error
        try:
            print(f"Logged in as {client.user} (ID: {client.user.id})")
            channel = client.get_channel(channel_id)
            if channel is None:
                channel = await client.fetch_channel(channel_id)

            guild = getattr(channel, "guild", None)
            guild_id = str(guild.id) if guild else None
            guild_name = guild.name if guild else "Direct Message"
            channel_name = getattr(channel, "name", str(channel_id))

            scope_label = "all time" if all_time else f"{year} ({tz_name}: {start_utc.isoformat()} .. {end_utc.isoformat()})"
            print(f"Exporting #{channel_name} ({channel_id}) in '{guild_name}' for {scope_label}")

            def _checkpoint(current_seen: dict[str, dict[str, Any]]) -> None:
                _write_export_atomic(
                    output_path,
                    current_seen,
                    year,
                    all_time,
                    tz_name,
                    start_utc,
                    end_utc,
                    guild_id,
                    guild_name,
                    channel_id,
                    channel_name,
                )

            if isinstance(channel, discord.ForumChannel):
                await _collect_threads(channel, start_utc, end_utc, seen)
            else:
                if not hasattr(channel, "history"):
                    raise RuntimeError(
                        f"Channel type '{type(channel).__name__}' does not support message history."
                    )
                main_count = await _collect_history(
                    channel,
                    main_after_obj,
                    end_utc,
                    seen,
                    label=f"#{channel_name}",
                    on_checkpoint=_checkpoint,
                )
                print(f"Fetched {main_count} top-level messages from #{channel_name}.")
                if include_threads:
                    await _collect_threads(channel, start_utc, end_utc, seen)

            messages = _write_export_atomic(
                output_path,
                seen,
                year,
                all_time,
                tz_name,
                start_utc,
                end_utc,
                guild_id,
                guild_name,
                channel_id,
                channel_name,
            )
            unique_authors = {m["author"]["id"] for m in messages}
            date_span = (
                f" ({messages[0]['created_at'][:10]} .. {messages[-1]['created_at'][:10]})"
                if messages
                else ""
            )
            print(
                f"Saved {len(messages)} messages from {len(unique_authors)} author(s)"
                f"{date_span} to {output_path}"
            )
        except BaseException as exc:  # noqa: BLE001
            export_error = exc
        finally:
            await client.close()

    try:
        await client.start(token)
    except discord.PrivilegedIntentsRequired as exc:
        raise RuntimeError(
            "Message Content Intent is not enabled in the Discord Developer Portal. "
            "Enable 'Message Content Intent' under Bot -> Privileged Gateway Intents "
            "(see SETUP.md), or re-run with --no-content-intent to fetch reactions/counts without text."
        ) from exc
    except discord.LoginFailure as exc:
        raise RuntimeError("Invalid DISCORD_BOT_TOKEN. Check your .env file.") from exc

    if export_error is not None:
        if isinstance(export_error, discord.Forbidden):
            raise RuntimeError(
                "Bot lacks permissions on this channel. Ensure 'View Channel' and "
                "'Read Message History' are enabled."
            ) from export_error
        if isinstance(export_error, discord.NotFound):
            raise RuntimeError(
                f"Channel ID {channel_id} not found, or bot is not in that server."
            ) from export_error
        raise export_error


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Export 2026 Discord channel messages to JSON.")
    parser.add_argument(
        "--channel-id",
        type=int,
        default=int(os.environ["CHANNEL_ID"]) if os.getenv("CHANNEL_ID", "").isdigit() else None,
        help="Target Discord channel ID (defaults to CHANNEL_ID in .env).",
    )
    parser.add_argument(
        "--year",
        type=int,
        default=int(os.getenv("YEAR", "2026")),
        help="Calendar year to export (default: 2026).",
    )
    parser.add_argument(
        "--timezone",
        default=os.getenv("TIMEZONE", "Asia/Kolkata"),
        help="IANA timezone for year boundaries (default: Asia/Kolkata).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Output JSON path (default: data/messages_<year>.json).",
    )
    parser.add_argument(
        "--all-time",
        action="store_true",
        help="Fetch entire channel history across all years instead of filtering to one year.",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume or top-up an existing JSON export by fetching only newer messages.",
    )
    parser.add_argument(
        "--no-threads",
        action="store_true",
        help="Skip threads inside the channel.",
    )
    parser.add_argument(
        "--no-content-intent",
        action="store_true",
        help="Connect without Message Content Intent (message text will be empty, reactions still work).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    token = os.getenv("DISCORD_BOT_TOKEN", "").strip()
    if not token or token == "your_bot_token_here":
        print("Error: DISCORD_BOT_TOKEN is missing in .env (see SETUP.md).", file=sys.stderr)
        return 1
    if args.channel_id is None:
        print("Error: --channel-id or numeric CHANNEL_ID in .env is required.", file=sys.stderr)
        return 1

    output_path = args.output or Path("data") / (
        "messages_all.json" if args.all_time else f"messages_{args.year}.json"
    )
    try:
        asyncio.run(
            export_channel(
                token=token,
                channel_id=args.channel_id,
                year=args.year,
                tz_name=args.timezone,
                output_path=output_path,
                include_threads=not args.no_threads,
                use_message_content_intent=not args.no_content_intent,
                all_time=args.all_time,
                resume=args.resume,
            )
        )
    except Exception as exc:  # noqa: BLE001
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
