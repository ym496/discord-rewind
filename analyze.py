"""Stage 2: Compute Discord Rewind statistics offline from exported JSON."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from jinja2 import Environment, FileSystemLoader, select_autoescape

CUSTOM_EMOJI_RE = re.compile(r"^<a?:([^:]+):(\d+)>$")
URL_RE = re.compile(r"https?://[^\s<>\"']+")
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".avif"}
VIDEO_EXTS = {".mp4", ".mov", ".webm", ".m4v"}
MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
AVATAR_COLORS = ["#5865f2", "#3ba55d", "#faa61a", "#eb459e", "#ed4245", "#00a8fc"]


def _normalize_unicode(text: str) -> str:
    """Strip Unicode variation selector-16 so ❤️ and ❤ match reliably."""
    return text.replace("\ufe0f", "")


def parse_emoji_query(raw: str) -> dict[str, Any]:
    """Parse user-supplied emoji string into a normalized matching spec."""
    cleaned = raw.strip()
    custom_match = CUSTOM_EMOJI_RE.match(cleaned)
    if custom_match:
        return {"kind": "id", "value": custom_match.group(2), "display": f":{custom_match.group(1)}:"}
    if cleaned.isdigit():
        return {"kind": "id", "value": cleaned, "display": cleaned}
    if len(cleaned) >= 3 and cleaned.startswith(":") and cleaned.endswith(":"):
        name = cleaned[1:-1]
        return {"kind": "name", "value": name.lower(), "display": cleaned}
    return {
        "kind": "text",
        "value": _normalize_unicode(cleaned).lower(),
        "display": cleaned,
    }


def reaction_matches(reaction: dict[str, Any], query: dict[str, Any]) -> bool:
    """Return True if a serialized reaction matches the parsed emoji query."""
    kind = query["kind"]
    val = query["value"]
    emoji_id = reaction.get("emoji_id")
    emoji_name = reaction.get("emoji_name") or ""
    is_custom = bool(reaction.get("is_custom"))

    if kind == "id":
        return emoji_id == val
    if kind == "name":
        return emoji_name.lower() == val
    if is_custom:
        return emoji_name.lower() == val
    return _normalize_unicode(emoji_name).lower() == val


def format_emoji_display(reaction: dict[str, Any]) -> str:
    """Human-readable emoji representation for reports."""
    name = reaction.get("emoji_name") or "unknown"
    if reaction.get("is_custom"):
        return f":{name}:"
    return name


def custom_emoji_cdn_url(reaction: dict[str, Any]) -> str | None:
    """Return Discord CDN URL for custom emojis, or None for Unicode."""
    emoji_id = reaction.get("emoji_id")
    if not reaction.get("is_custom") or not emoji_id:
        return None
    ext = "gif" if reaction.get("animated") else "webp"
    return f"https://cdn.discordapp.com/emojis/{emoji_id}.{ext}?size=44&quality=lossless"


def _classify_url_kind(url: str, content_type: str | None = None, filename: str | None = None) -> str:
    """Classify an attachment or URL as 'image', 'video', or 'file'."""
    if content_type:
        ct = content_type.lower()
        if ct.startswith("image/"):
            return "image"
        if ct.startswith("video/"):
            return "video"
    path_name = (filename or urllib.parse.urlparse(url).path).lower()
    for ext in IMAGE_EXTS:
        if path_name.endswith(ext):
            return "image"
    for ext in VIDEO_EXTS:
        if path_name.endswith(ext):
            return "video"
    return "file"


def is_media_or_link_post(msg: dict[str, Any]) -> bool:
    """True for images, videos, file attachments, embeds, or link posts (Reddit/X/etc.)."""
    if msg.get("attachments"):
        return True
    if msg.get("embeds") or int(msg.get("embeds_count") or 0) > 0:
        return True
    content = msg.get("content") or ""
    return bool(URL_RE.search(content))


def _extract_post_media(msg: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect renderable image/video media from attachments, embeds, and direct URLs."""
    media: list[dict[str, Any]] = []
    seen_urls: set[str] = set()

    for att in msg.get("attachments") or []:
        url = att.get("url") or ""
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        filename = att.get("filename") or Path(urllib.parse.urlparse(url).path).name or "attachment"
        media.append(
            {
                "kind": _classify_url_kind(url, att.get("content_type"), filename),
                "url": url,
                "filename": filename,
                "is_local": False,
            }
        )

    for emb in msg.get("embeds") or []:
        vid_url = emb.get("video_url")
        img_url = emb.get("image_url") or emb.get("thumbnail_url")
        if vid_url and vid_url not in seen_urls:
            seen_urls.add(vid_url)
            kind = _classify_url_kind(vid_url)
            if kind != "file":
                media.append(
                    {
                        "kind": kind,
                        "url": vid_url,
                        "filename": emb.get("title") or "embedded video",
                        "is_local": False,
                    }
                )
        elif img_url and img_url not in seen_urls:
            seen_urls.add(img_url)
            media.append(
                {
                    "kind": "image",
                    "url": img_url,
                    "filename": emb.get("title") or "embedded image",
                    "is_local": False,
                }
            )

    content = msg.get("content") or ""
    for raw_url in URL_RE.findall(content):
        url = raw_url.rstrip(").,;!?")
        if url in seen_urls:
            continue
        kind = _classify_url_kind(url)
        if kind in {"image", "video"}:
            seen_urls.add(url)
            filename = Path(urllib.parse.urlparse(url).path).name or "linked media"
            media.append({"kind": kind, "url": url, "filename": filename, "is_local": False})

    return media


def _post_preview(msg: dict[str, Any], max_len: int = 120) -> str:
    content = " ".join((msg.get("content") or "").split())
    if len(content) > max_len:
        return content[: max_len - 1] + "…"
    if content:
        return content
    attachments = msg.get("attachments") or []
    if attachments:
        return f"[{attachments[0].get('filename') or 'attachment'}]"
    if msg.get("embeds_count") or msg.get("embeds"):
        return "[embed]"
    return "[empty message]"


def _avatar_color(uid: str) -> str:
    idx = sum(ord(ch) for ch in uid) % len(AVATAR_COLORS)
    return AVATAR_COLORS[idx]


def _compute_view(
    messages: list[dict[str, Any]],
    query: dict[str, Any],
    tz: ZoneInfo,
    year_label: str,
    effective_tz: str,
    meta: dict[str, Any],
    bots_excluded: int,
    mode_label: str,
) -> dict[str, Any]:
    """Compute statistics, user leaderboard, top-3 user posts, and Discord feed for one message slice."""
    users: dict[str, dict[str, Any]] = {}
    user_target_posts: dict[str, list[dict[str, Any]]] = {}
    user_rxn_freq: dict[str, Counter[int]] = {}
    user_emoji_counts: dict[str, dict[str, dict[str, Any]]] = {}
    emoji_totals: dict[str, dict[str, Any]] = {}
    monthly_buckets: list[dict[str, Any]] = [
        {"month": name, "posts": 0, "target_reactions": 0, "all_reactions": 0}
        for name in MONTH_NAMES
    ]

    total_target_reactions = 0
    total_target_normal = 0
    total_target_burst = 0
    total_all_reactions = 0
    total_media_posts = 0
    target_posts: list[dict[str, Any]] = []
    matched_custom_urls: dict[str, tuple[int, str, str]] = {}

    for msg in messages:
        author = msg.get("author") or {}
        uid = str(author.get("id") or "unknown")
        display_name = author.get("display_name") or author.get("username") or uid
        username = author.get("username") or display_name
        avatar_url = author.get("avatar_url")

        if uid not in users:
            users[uid] = {
                "author_id": uid,
                "username": username,
                "display_name": display_name,
                "avatar_url": avatar_url,
                "avatar_color": _avatar_color(uid),
                "initial": display_name[:1].upper() if display_name else "?",
                "posts": 0,
                "media_posts": 0,
                "target_reactions": 0,
                "target_normal": 0,
                "target_burst": 0,
                "all_reactions": 0,
                "best_post_count": 0,
                "best_post_jump_url": "",
                "best_post_id": "",
            }
            user_target_posts[uid] = []
            user_rxn_freq[uid] = Counter()
            user_emoji_counts[uid] = {}

        u = users[uid]
        u["posts"] += 1

        media = _extract_post_media(msg)
        if is_media_or_link_post(msg):
            u["media_posts"] += 1
            total_media_posts += 1

        dt_utc = datetime.fromisoformat(msg["created_at"])
        dt_local = dt_utc.astimezone(tz)

        msg_target_count = 0
        msg_target_normal = 0
        msg_target_burst = 0
        msg_total_reactions = 0
        post_reactions: list[dict[str, Any]] = []

        for rxn in msg.get("reactions") or []:
            cnt = int(rxn.get("count") or 0)
            norm = int(rxn.get("normal_count") or cnt)
            burst = int(rxn.get("burst_count") or 0)
            msg_total_reactions += cnt

            disp = format_emoji_display(rxn)
            ekey = rxn.get("emoji_key") or disp
            is_target = reaction_matches(rxn, query)
            cdn_url = custom_emoji_cdn_url(rxn)

            if ekey not in emoji_totals:
                emoji_totals[ekey] = {
                    "emoji_key": ekey,
                    "display": disp,
                    "is_custom": bool(rxn.get("is_custom")),
                    "emoji_url": cdn_url,
                    "count": 0,
                    "post_count": 0,
                }
            emoji_totals[ekey]["count"] += cnt
            emoji_totals[ekey]["post_count"] += 1

            if ekey not in user_emoji_counts[uid]:
                user_emoji_counts[uid][ekey] = {
                    "display": disp,
                    "emoji_url": cdn_url,
                    "count": 0,
                }
            user_emoji_counts[uid][ekey]["count"] += cnt

            post_reactions.append(
                {
                    "display": disp,
                    "is_custom": bool(rxn.get("is_custom")),
                    "emoji_url": cdn_url,
                    "count": cnt,
                    "normal_count": norm,
                    "burst_count": burst,
                    "is_target": is_target,
                }
            )

            if is_target:
                msg_target_count += cnt
                msg_target_normal += norm
                msg_target_burst += burst
                if cdn_url:
                    prev_cnt, _, _ = matched_custom_urls.get(ekey, (0, cdn_url, disp))
                    matched_custom_urls[ekey] = (prev_cnt + cnt, cdn_url, disp)

        u["target_reactions"] += msg_target_count
        u["target_normal"] += msg_target_normal
        u["target_burst"] += msg_target_burst
        u["all_reactions"] += msg_total_reactions
        user_rxn_freq[uid][msg_target_count] += 1

        total_target_reactions += msg_target_count
        total_target_normal += msg_target_normal
        total_target_burst += msg_target_burst
        total_all_reactions += msg_total_reactions

        m_idx = dt_local.month - 1
        monthly_buckets[m_idx]["posts"] += 1
        monthly_buckets[m_idx]["target_reactions"] += msg_target_count
        monthly_buckets[m_idx]["all_reactions"] += msg_total_reactions

        if msg_target_count > 0:
            post_obj = {
                "id": msg["id"],
                "author_id": uid,
                "author_name": display_name,
                "author_username": username,
                "author_avatar_url": avatar_url,
                "avatar_color": u["avatar_color"],
                "initial": u["initial"],
                "jump_url": msg.get("jump_url") or "",
                "is_forwarded": bool(msg.get("is_forwarded")),
                "created_at_iso": dt_local.isoformat(),
                "created_at_ts": dt_local.timestamp(),
                "created_at_display": dt_local.strftime("%d %b %Y, %H:%M"),
                "content": msg.get("content") or "",
                "preview": _post_preview(msg),
                "media": media,
                "embeds": [
                    e for e in (msg.get("embeds") or []) if e.get("title") or e.get("description")
                ],
                "reactions": sorted(
                    post_reactions, key=lambda r: (not r["is_target"], -r["count"])
                ),
                "target_count": msg_target_count,
                "total_reactions": msg_total_reactions,
            }
            target_posts.append(post_obj)
            user_target_posts[uid].append(post_obj)

    n_total = len(messages)
    user_list: list[dict[str, Any]] = []
    for uid, u in users.items():
        u["reactions_per_post"] = (u["target_reactions"] / u["posts"]) if u["posts"] else 0.0
        u["avg_reactions"] = u["reactions_per_post"]
        u["posts_per_reaction"] = (
            (u["posts"] / u["target_reactions"]) if u["target_reactions"] > 0 else None
        )
        u["post_share_pct"] = (u["posts"] / n_total * 100.0) if n_total else 0.0
        u["reaction_share_pct"] = (
            (u["target_reactions"] / total_target_reactions * 100.0)
            if total_target_reactions
            else 0.0
        )

        u_posts_sorted = sorted(
            user_target_posts[uid],
            key=lambda p: (p["target_count"], p["total_reactions"], p["created_at_ts"]),
            reverse=True,
        )
        u["top_3_posts"] = u_posts_sorted[:3]
        u["reaction_breakdown"] = [
            {
                "reactions": rxn_cnt,
                "posts": post_cnt,
                "pct": round((post_cnt / u["posts"]) * 100.0, 1) if u["posts"] else 0.0,
            }
            for rxn_cnt, post_cnt in sorted(user_rxn_freq[uid].items(), reverse=True)
        ]
        u["emoji_breakdown"] = sorted(
            user_emoji_counts[uid].values(), key=lambda item: item["count"], reverse=True
        )
        if u_posts_sorted:
            u["best_post_count"] = u_posts_sorted[0]["target_count"]
            u["best_post_jump_url"] = u_posts_sorted[0]["jump_url"]
            u["best_post_id"] = u_posts_sorted[0]["id"]
        user_list.append(u)

    user_list.sort(key=lambda x: (x["target_reactions"], x["posts"]), reverse=True)
    target_posts.sort(
        key=lambda p: (p["target_count"], p["total_reactions"], p["created_at_ts"]),
        reverse=True,
    )

    authors_with_target_posts = sorted(
        {p["author_id"]: p["author_name"] for p in target_posts}.items(),
        key=lambda item: item[1].lower(),
    )
    top_emojis = sorted(emoji_totals.values(), key=lambda e: e["count"], reverse=True)[:12]

    target_emoji_url = None
    target_emoji_display = query["display"]
    if matched_custom_urls:
        _, target_emoji_url, target_emoji_display = max(
            matched_custom_urls.values(), key=lambda item: item[0]
        )

    return {
        "overview": {
            "year": year_label,
            "timezone": effective_tz,
            "guild_name": meta.get("guild_name") or "Discord Server",
            "channel_name": meta.get("channel_name") or "channel",
            "channel_id": meta.get("channel_id") or "",
            "target_emoji": target_emoji_display,
            "target_emoji_url": target_emoji_url,
            "mode": mode_label,
            "total_messages": n_total,
            "unique_authors": len(user_list),
            "media_posts": total_media_posts,
            "reacted_posts": len(target_posts),
            "total_target_reactions": total_target_reactions,
            "total_target_normal": total_target_normal,
            "total_target_burst": total_target_burst,
            "avg_per_post": (total_target_reactions / n_total) if n_total else 0.0,
            "posts_per_reaction": (n_total / total_target_reactions)
            if total_target_reactions > 0
            else None,
            "total_all_reactions": total_all_reactions,
            "bots_excluded": bots_excluded,
        },
        "users": user_list,
        "target_posts": target_posts,
        "authors_with_target_posts": [
            {"id": aid, "name": aname} for aid, aname in authors_with_target_posts
        ],
        "top_emojis": top_emojis,
        "monthly": monthly_buckets,
    }


def analyze_messages(
    data: dict[str, Any],
    target_emoji: str,
    tz_name: str | None = None,
    include_bots: bool = False,
    media_only: bool = False,
) -> dict[str, Any]:
    """Compute Rewind statistics across both All Posts and Media & Links Only views."""
    meta = data.get("metadata", {})
    raw_messages = data.get("messages", [])
    effective_tz = tz_name or meta.get("timezone") or "UTC"
    tz = ZoneInfo(effective_tz)
    year_label = str(meta.get("year") or "2026")
    query = parse_emoji_query(target_emoji)

    bots_excluded = 0
    messages: list[dict[str, Any]] = []
    for msg in raw_messages:
        author = msg.get("author") or {}
        if not include_bots and author.get("is_bot"):
            bots_excluded += 1
            continue
        messages.append(msg)

    media_messages = [m for m in messages if is_media_or_link_post(m)]
    all_view = _compute_view(
        messages, query, tz, year_label, effective_tz, meta, bots_excluded, "all"
    )
    media_view = _compute_view(
        media_messages, query, tz, year_label, effective_tz, meta, bots_excluded, "media"
    )
    if not media_view["overview"]["target_emoji_url"] and all_view["overview"]["target_emoji_url"]:
        media_view["overview"]["target_emoji_url"] = all_view["overview"]["target_emoji_url"]
        media_view["overview"]["target_emoji"] = all_view["overview"]["target_emoji"]

    primary = media_view if media_only else all_view
    return {
        **primary,
        "views": {
            "all": all_view,
            "media": media_view,
        },
    }


def _safe_media_filename(prefix: str, url: str, fallback: str) -> str:
    parsed_name = Path(urllib.parse.urlparse(url).path).name or fallback
    clean = re.sub(r"[^A-Za-z0-9._-]", "_", parsed_name)[:80]
    url_hash = hashlib.sha1(url.encode("utf-8")).hexdigest()[:8]
    return f"{prefix}_{url_hash}_{clean}"


def cache_post_media(report: dict[str, Any], out_dir: Path) -> int:
    """Download target-post media & avatars locally into <out_dir>/media/ so links never expire."""
    media_dir = out_dir / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    downloaded = 0
    url_cache: dict[str, str] = {}

    def _fetch_to_local(url: str, filename: str) -> str | None:
        nonlocal downloaded
        if url in url_cache:
            return url_cache[url]
        target = media_dir / filename
        if target.exists() and target.stat().st_size > 0:
            rel = f"media/{filename}"
            url_cache[url] = rel
            return rel
        req = urllib.request.Request(url, headers={"User-Agent": "discord-rewind/0.1"})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = resp.read()
            target.write_bytes(data)
            downloaded += 1
            if downloaded % 25 == 0:
                print(f"  Cached {downloaded} media files...")
            rel = f"media/{filename}"
            url_cache[url] = rel
            return rel
        except (urllib.error.URLError, TimeoutError, OSError):
            return None

    views_to_update = list((report.get("views") or {}).values()) or [report]
    for view in views_to_update:
        t_url = view["overview"].get("target_emoji_url") or ""
        if t_url and not t_url.startswith("media/"):
            t_name = _safe_media_filename("emoji_target", t_url, "emoji.webp")
            local_t = _fetch_to_local(t_url, t_name)
            if local_t:
                view["overview"]["target_emoji_url"] = local_t

        for e in view.get("top_emojis") or []:
            e_url = e.get("emoji_url") or ""
            if e_url and not e_url.startswith("media/"):
                e_name = _safe_media_filename("emoji", e_url, "emoji.webp")
                local_e = _fetch_to_local(e_url, e_name)
                if local_e:
                    e["emoji_url"] = local_e

        for post in view["target_posts"]:
            for item in post["media"]:
                if item["kind"] not in {"image", "video"} or item.get("is_local"):
                    continue
                fname = _safe_media_filename(post["id"], item["url"], item["filename"])
                local_rel = _fetch_to_local(item["url"], fname)
                if local_rel:
                    item["url"] = local_rel
                    item["is_local"] = True
            for rxn in post.get("reactions") or []:
                r_url = rxn.get("emoji_url") or ""
                if r_url and not r_url.startswith("media/"):
                    r_name = _safe_media_filename("emoji", r_url, "emoji.webp")
                    local_r = _fetch_to_local(r_url, r_name)
                    if local_r:
                        rxn["emoji_url"] = local_r
            av_url = post.get("author_avatar_url") or ""
            if av_url and not av_url.startswith("media/"):
                av_name = _safe_media_filename(f"av_{post['author_id']}", av_url, "avatar.png")
                local_av = _fetch_to_local(av_url, av_name)
                if local_av:
                    post["author_avatar_url"] = local_av

        for u in view["users"]:
            av_url = u.get("avatar_url") or ""
            if av_url and not av_url.startswith("media/"):
                av_name = _safe_media_filename(f"av_{u['author_id']}", av_url, "avatar.png")
                local_av = _fetch_to_local(av_url, av_name)
                if local_av:
                    u["avatar_url"] = local_av
            for e in u.get("emoji_breakdown") or []:
                e_url = e.get("emoji_url") or ""
                if e_url and not e_url.startswith("media/"):
                    e_name = _safe_media_filename("emoji", e_url, "emoji.webp")
                    local_e = _fetch_to_local(e_url, e_name)
                    if local_e:
                        e["emoji_url"] = local_e

    return downloaded


def render_markdown(report: dict[str, Any]) -> str:
    """Render a clean Markdown summary report."""
    ov = report["overview"]
    mode_note = "Media & Link Posts Only" if ov.get("mode") == "media" else "All Posts"
    lines: list[str] = [
        f"# {ov['year']} Discord Rewind — #{ov['channel_name']} ({ov['guild_name']})",
        "",
        f"* **Target Emoji:** {ov['target_emoji']}  |  **Scope:** {mode_note}  |  **Timezone:** `{ov['timezone']}`",
        f"* **Total Posts:** {ov['total_messages']:,} ({ov['media_posts']:,} with media/links) across **{ov['unique_authors']:,}** user(s)",
        f"* **Total {ov['target_emoji']} Reactions:** {ov['total_target_reactions']:,} across {ov['reacted_posts']:,} post(s) ({ov['avg_per_post']:.2f} {ov['target_emoji']}/post)",
        f"* **Total Reactions (All Emojis):** {ov['total_all_reactions']:,}",
        "",
        f"## User Leaderboard ({ov['target_emoji']})",
        "",
        f"| # | User | Posts | {ov['target_emoji']} Reactions | {ov['target_emoji']} / Post | Posts / {ov['target_emoji']} | Best Post | Total Reactions (All Emojis) |",
        "| ---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]

    for idx, u in enumerate(report["users"][:25], start=1):
        ppr = f"{u['posts_per_reaction']:.1f}" if u["posts_per_reaction"] is not None else "—"
        best_str = f"{u['best_post_count']} {ov['target_emoji']}" if u["best_post_count"] > 0 else "—"
        lines.append(
            f"| {idx} | {u['display_name']} | {u['posts']:,} | {u['target_reactions']:,} | "
            f"{u['reactions_per_post']:.2f} | {ppr} | {best_str} | {u['all_reactions']:,} |"
        )

    lines.extend(["", f"## Top Posts by {ov['target_emoji']}", ""])
    if report["target_posts"]:
        for idx, p in enumerate(report["target_posts"][:10], start=1):
            jump = f" ([open]({p['jump_url']}))" if p.get("jump_url") else ""
            lines.append(
                f"{idx}. **{p['author_name']}** — **{p['target_count']} {ov['target_emoji']}** "
                f"(`{p['created_at_display']}`): {p['preview']}{jump}"
            )
    else:
        lines.append(f"_No posts received {ov['target_emoji']} reactions._")

    lines.extend(["", "## Top Channel Emojis", ""])
    if report["top_emojis"]:
        lines.append(
            "  •  ".join(f"{e['display']} **{e['count']:,}**" for e in report["top_emojis"][:10])
        )
    else:
        lines.append("_No emoji reactions recorded._")

    lines.append("")
    return "\n".join(lines)


def render_html(report: dict[str, Any], template_dir: Path | None = None) -> str:
    """Render interactive HTML Rewind dashboard containing both All and Media-Only views."""
    tpl_dir = template_dir or (Path(__file__).resolve().parent / "templates")
    env = Environment(
        loader=FileSystemLoader(str(tpl_dir)),
        autoescape=select_autoescape(["html", "xml"]),
    )
    template = env.get_template("rewind.html.j2")

    views = report.get("views") or {"all": report, "media": report}
    payload = {
        "default_mode": report["overview"].get("mode", "all"),
        "views": views,
    }

    return template.render(
        ov=report["overview"],
        all_count=views["all"]["overview"]["total_messages"],
        media_count=views["media"]["overview"]["total_messages"],
        app_payload_json=json.dumps(payload, ensure_ascii=False).replace("</", "<\\/"),
    )


def print_terminal_summary(report: dict[str, Any]) -> None:
    """Print a concise summary to stdout."""
    ov = report["overview"]
    print(f"\n=== {ov['year']} Discord Rewind: #{ov['channel_name']} ({ov['guild_name']}) [{ov['mode']}] ===")
    print(
        f"Posts: {ov['total_messages']:,} | Users: {ov['unique_authors']:,} | "
        f"{ov['target_emoji']} Reactions: {ov['total_target_reactions']:,} "
        f"({ov['avg_per_post']:.2f}/post) | All Reactions: {ov['total_all_reactions']:,}"
    )
    for idx, u in enumerate(report["users"][:10], start=1):
        ppr = f"{u['posts_per_reaction']:.1f}" if u["posts_per_reaction"] is not None else "—"
        print(
            f"  {idx:>2}. {u['display_name']:<20} {u['target_reactions']:>4} {ov['target_emoji']}  "
            f"posts={u['posts']:<4} ({u['reactions_per_post']:.2f}/post, {ppr} posts/{ov['target_emoji']}, best={u['best_post_count']})"
        )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    load_dotenv()
    year = os.getenv("YEAR", "2026")
    parser = argparse.ArgumentParser(description="Analyze exported Discord messages offline.")
    parser.add_argument(
        "--input",
        type=Path,
        default=Path("data") / f"messages_{year}.json",
        help="Input JSON exported by fetch.py.",
    )
    parser.add_argument(
        "--emoji",
        default=os.getenv("TARGET_EMOJI", "😂"),
        help="Target emoji (Unicode like '😂', custom name ':pepe:', or emoji ID).",
    )
    parser.add_argument(
        "--timezone",
        default=None,
        help="Override timezone from exported metadata (e.g. Asia/Kolkata, UTC).",
    )
    parser.add_argument(
        "--media-only",
        action="store_true",
        help="Default Markdown/HTML view to media & link posts only (HTML always includes toggle).",
    )
    parser.add_argument(
        "--include-bots",
        action="store_true",
        help="Include bot messages in statistics (excluded by default).",
    )
    parser.add_argument(
        "--cache-media",
        action="store_true",
        help="Download images/videos/avatars for reacted posts to data/media/ so links don't expire.",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path("data"),
        help="Directory for rewind_<year>.md and rewind_<year>.html (default: data/).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not args.input.exists():
        print(
            f"Error: input file '{args.input}' not found. Run 'uv run python fetch.py' first.",
            file=sys.stderr,
        )
        return 1

    data = json.loads(args.input.read_text(encoding="utf-8"))
    report = analyze_messages(
        data=data,
        target_emoji=args.emoji,
        tz_name=args.timezone,
        include_bots=args.include_bots,
        media_only=args.media_only,
    )

    year = report["overview"]["year"]
    args.out_dir.mkdir(parents=True, exist_ok=True)
    if args.cache_media:
        cached_count = cache_post_media(report, args.out_dir)
        print(f"Cached {cached_count} new media file(s) under {args.out_dir / 'media'}.")

    md_path = args.out_dir / f"rewind_{year}.md"
    html_path = args.out_dir / f"rewind_{year}.html"

    md_path.write_text(render_markdown(report), encoding="utf-8")
    html_path.write_text(render_html(report), encoding="utf-8")

    print_terminal_summary(report)
    print(f"\nGenerated Markdown report: {md_path}")
    print(f"Generated HTML dashboard:  {html_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
