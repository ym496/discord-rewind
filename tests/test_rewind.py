"""Unit tests for Discord Rewind fetcher serialization and offline analyzer."""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import analyze
import fetch


def _make_mock_message(
    msg_id: int,
    author_id: int,
    username: str,
    created_at_utc: datetime,
    content: str = "",
    reactions: list[tuple[object, int, int, int]] | None = None,
    attachments: list[tuple[str, str]] | None = None,
    embeds: list[dict[str, object]] | None = None,
    snapshots: list[SimpleNamespace] | None = None,
    is_bot: bool = False,
) -> SimpleNamespace:
    rxn_objs = [
        SimpleNamespace(emoji=emoji, count=total, normal_count=normal, burst_count=burst)
        for emoji, total, normal, burst in (reactions or [])
    ]
    att_objs = [
        SimpleNamespace(filename=fn, url=url, content_type="image/png")
        for fn, url in (attachments or [])
    ]
    emb_objs = [
        SimpleNamespace(
            title=e.get("title"),
            description=e.get("description"),
            url=e.get("url"),
            image=SimpleNamespace(url=e["image_url"]) if e.get("image_url") else None,
            thumbnail=SimpleNamespace(url=e["thumbnail_url"]) if e.get("thumbnail_url") else None,
            video=SimpleNamespace(url=e["video_url"]) if e.get("video_url") else None,
            provider=SimpleNamespace(name=e["provider_name"]) if e.get("provider_name") else None,
        )
        for e in (embeds or [])
    ]
    return SimpleNamespace(
        id=msg_id,
        channel=SimpleNamespace(id=555),
        jump_url=f"https://discord.com/channels/111/555/{msg_id}",
        created_at=created_at_utc,
        author=SimpleNamespace(
            id=author_id,
            name=username,
            display_name=username.title(),
            display_avatar=SimpleNamespace(url=f"https://cdn.example/{author_id}.png"),
            bot=is_bot,
        ),
        content=content,
        attachments=att_objs,
        embeds=emb_objs,
        message_snapshots=snapshots or [],
        mentions=[],
        reference=None,
        reactions=rxn_objs,
        pinned=False,
    )


def test_year_bounds_asia_kolkata() -> None:
    start_utc, end_utc = fetch.year_bounds(2026, "Asia/Kolkata")
    assert start_utc == datetime(2025, 12, 31, 18, 30, 0, tzinfo=timezone.utc)
    assert end_utc == datetime(2026, 12, 31, 18, 30, 0, tzinfo=timezone.utc)


def test_serialize_message_and_forwarded_snapshot() -> None:
    custom_emoji = SimpleNamespace(name="pepelaugh", id=987654321, animated=False)
    snap = SimpleNamespace(
        content="forwarded meme caption",
        attachments=[SimpleNamespace(filename="fwd.png", url="https://cdn.example/fwd.png", content_type="image/png")],
        embeds=[],
    )
    msg = _make_mock_message(
        msg_id=1001,
        author_id=42,
        username="alice",
        created_at_utc=datetime(2026, 3, 15, 12, 0, tzinfo=timezone.utc),
        content="",
        reactions=[("😂", 7, 5, 2), (custom_emoji, 3, 3, 0)],
        snapshots=[snap],
    )

    serialized = fetch.serialize_message(msg)
    assert serialized["id"] == "1001"
    assert serialized["is_forwarded"] is True
    assert serialized["content"] == "forwarded meme caption"
    assert serialized["attachments"][0]["filename"] == "fwd.png"
    assert serialized["reactions"][0]["normal_count"] == 5
    assert serialized["reactions"][0]["burst_count"] == 2
    assert serialized["reactions"][1]["emoji_id"] == "987654321"


def test_emoji_matching_variants() -> None:
    unicode_rxn = {"emoji_name": "❤️", "emoji_id": None, "is_custom": False}
    custom_rxn = {"emoji_name": "PepeLaugh", "emoji_id": "999888", "is_custom": True}

    assert analyze.reaction_matches(unicode_rxn, analyze.parse_emoji_query("❤"))
    assert analyze.reaction_matches(unicode_rxn, analyze.parse_emoji_query("❤️"))
    assert analyze.reaction_matches(custom_rxn, analyze.parse_emoji_query(":pepelaugh:"))
    assert analyze.reaction_matches(custom_rxn, analyze.parse_emoji_query("<:PepeLaugh:999888>"))
    assert analyze.reaction_matches(custom_rxn, analyze.parse_emoji_query("999888"))
    assert not analyze.reaction_matches(custom_rxn, analyze.parse_emoji_query("😂"))


def test_all_vs_media_views_posts_per_reaction_and_top3(tmp_path: Path) -> None:
    custom_emoji = SimpleNamespace(name="kekw", id=777, animated=False)
    raw_msgs = [
        _make_mock_message(
            1,
            10,
            "alice",
            datetime(2026, 1, 10, 10, 0, tzinfo=timezone.utc),
            content="",
            reactions=[("😂", 10, 8, 2), ("🔥", 3, 3, 0)],
            attachments=[("a.png", "https://cdn.example/a.png")],
        ),
        _make_mock_message(
            2,
            10,
            "alice",
            datetime(2026, 1, 11, 10, 0, tzinfo=timezone.utc),
            content="https://www.reddit.com/r/memes/comments/abc/",
            reactions=[("😂", 4, 4, 0)],
            embeds=[{"title": "Reddit meme", "image_url": "https://i.redd.it/meme.jpg"}],
        ),
        _make_mock_message(
            3,
            10,
            "alice",
            datetime(2026, 1, 12, 10, 0, tzinfo=timezone.utc),
            content="https://cdn.example/video.mp4",
            reactions=[("😂", 2, 2, 0)],
        ),
        _make_mock_message(
            4,
            10,
            "alice",
            datetime(2026, 1, 13, 10, 0, tzinfo=timezone.utc),
            content="text joke </script>",
            reactions=[("😂", 1, 1, 0)],
        ),
        _make_mock_message(
            5,
            10,
            "alice",
            datetime(2026, 1, 14, 10, 0, tzinfo=timezone.utc),
            content="just chatting lol",
            reactions=[],
        ),
        _make_mock_message(
            6,
            10,
            "alice",
            datetime(2026, 1, 15, 10, 0, tzinfo=timezone.utc),
            content="",
            attachments=[("zero.png", "https://cdn.example/zero.png")],
            reactions=[],
        ),
        _make_mock_message(
            7,
            20,
            "bob",
            datetime(2026, 2, 5, 14, 0, tzinfo=timezone.utc),
            content="no laugh",
            reactions=[(custom_emoji, 3, 3, 0)],
        ),
        _make_mock_message(
            8,
            99,
            "memebot",
            datetime(2026, 2, 6, 12, 0, tzinfo=timezone.utc),
            content="bot ping",
            reactions=[("😂", 50, 50, 0)],
            is_bot=True,
        ),
    ]

    export_data = {
        "metadata": {
            "year": 2026,
            "timezone": "Asia/Kolkata",
            "guild_name": "Community Guild",
            "channel_name": "memes",
            "channel_id": "555",
        },
        "messages": [fetch.serialize_message(m) for m in raw_msgs],
    }

    report = analyze.analyze_messages(export_data, target_emoji="😂", tz_name="Asia/Kolkata")
    all_view = report["views"]["all"]
    media_view = report["views"]["media"]

    assert all_view["overview"]["total_messages"] == 7
    assert all_view["overview"]["total_target_reactions"] == 17
    assert all_view["overview"]["total_all_reactions"] == 23

    assert media_view["overview"]["total_messages"] == 4
    assert media_view["overview"]["total_target_reactions"] == 16

    alice_all = next(u for u in all_view["users"] if u["username"] == "alice")
    alice_media = next(u for u in media_view["users"] if u["username"] == "alice")
    bob_all = next(u for u in all_view["users"] if u["username"] == "bob")

    assert alice_all["posts"] == 6
    assert alice_all["target_reactions"] == 17
    assert math.isclose(alice_all["posts_per_reaction"], 6 / 17)
    assert math.isclose(alice_all["reactions_per_post"], 17 / 6)
    assert alice_all["best_post_count"] == 10
    assert alice_all["best_post_jump_url"].endswith("/1")
    assert [p["target_count"] for p in alice_all["top_3_posts"]] == [10, 4, 2]
    assert [(r["reactions"], r["posts"]) for r in alice_all["reaction_breakdown"]] == [
        (10, 1),
        (4, 1),
        (2, 1),
        (1, 1),
        (0, 2),
    ]
    assert alice_all["emoji_breakdown"][0]["display"] == "😂"
    assert alice_all["emoji_breakdown"][0]["count"] == 17
    assert alice_all["emoji_breakdown"][1]["display"] == "🔥"
    assert alice_all["emoji_breakdown"][1]["count"] == 3

    assert alice_media["posts"] == 4
    assert alice_media["target_reactions"] == 16
    assert math.isclose(alice_media["posts_per_reaction"], 4 / 16)

    assert bob_all["posts_per_reaction"] is None
    assert bob_all["top_3_posts"] == []
    assert bob_all["all_reactions"] == 3

    input_json = tmp_path / "messages_2026.json"
    input_json.write_text(json.dumps(export_data), encoding="utf-8")
    rc = analyze.main(["--input", str(input_json), "--emoji", "😂", "--out-dir", str(tmp_path)])
    assert rc == 0

    md_text = (tmp_path / "rewind_2026.md").read_text(encoding="utf-8")
    html_text = (tmp_path / "rewind_2026.html").read_text(encoding="utf-8")
    assert "Posts / 😂" in md_text
    assert "Media &amp; Links" in html_text
    assert "Open in Discord" in html_text
    assert "thPostsPerTarget" in html_text
    assert "userModal" in html_text
    assert "modalTabStats" in html_text
    assert "Posts & Stats" in html_text
    assert "leaderboardFooter" in html_text
    assert "Click any username" not in html_text
    assert "Embedded Discord view" not in html_text
    assert "text joke </script>" not in html_text
    assert "text joke <\\/script>" in html_text

    custom_report = analyze.analyze_messages(export_data, target_emoji="kekw", tz_name="Asia/Kolkata")
    assert custom_report["overview"]["target_emoji"] == ":kekw:"
    assert (
        custom_report["overview"]["target_emoji_url"]
        == "https://cdn.discordapp.com/emojis/777.webp?size=44&quality=lossless"
    )
    assert (
        custom_report["views"]["media"]["overview"]["target_emoji_url"]
        == "https://cdn.discordapp.com/emojis/777.webp?size=44&quality=lossless"
    )
    custom_html = analyze.render_html(custom_report)
    assert "https://cdn.discordapp.com/emojis/777.webp?size=44&quality=lossless" in custom_html
    assert "custom-select" in custom_html
