"""Tests for AutoMod rules, escalation safeguards, and cog loading."""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bot"))

from config import BotConfig
from database import Database
from main import COGS, ModerationBot
from services.automod_service import AutoModService
from services.logging_service import LoggingService
from services.punishment_service import PunishmentService


def _default_automod_cfg() -> dict:
    return {
        "enabled": 1,
        "anti_spam": 1,
        "anti_flood": 1,
        "duplicate_detection": 1,
        "mention_spam": 1,
        "emoji_spam": 1,
        "suspicious_links": 1,
        "invite_links": 1,
        "bad_words": 1,
        "excessive_caps": 1,
        "repeated_chars": 1,
        "new_account_protection": 1,
        "raid_detection": 1,
        "spam_threshold": 4,
        "spam_window_seconds": 5,
        "flood_threshold": 8,
        "flood_window_seconds": 10,
        "mention_limit": 5,
        "emoji_limit": 6,
        "caps_percentage": 75,
        "caps_min_length": 10,
        "repeated_char_limit": 6,
        "min_account_age_hours": 24,
        "raid_join_threshold": 4,
        "raid_window_seconds": 15,
        "bad_words_list": ["badword"],
        "allowed_domains": ["github.com"],
        "ignored_channels": [],
        "ignored_roles": [],
    }


def test_automod_message_rules() -> None:
    svc = AutoModService()
    cfg = _default_automod_cfg()

    assert svc.check_message_rules(1, 10, "Join discord.gg/abc123", 0, cfg, now=1.0).rule_name == "invite_links"
    assert svc.check_message_rules(1, 11, "Check https://bit.ly/xyz", 0, cfg, now=1.0).rule_name == "suspicious_links"
    assert svc.check_message_rules(1, 12, "Check https://github.com/org/repo", 0, cfg, now=1.0) is None
    assert svc.check_message_rules(1, 13, "This has badword inside", 0, cfg, now=1.0).rule_name == "bad_words"
    assert svc.check_message_rules(1, 14, "STOP SHOUTING RIGHT NOW", 0, cfg, now=1.0).rule_name == "excessive_caps"
    assert svc.check_message_rules(1, 15, "heyyyyyyyyy", 0, cfg, now=1.0).rule_name == "repeated_chars"
    assert svc.check_message_rules(1, 16, "hi", 6, cfg, now=1.0).rule_name == "mention_spam"
    assert svc.check_message_rules(1, 17, "😀😀😀😀😀😀", 0, cfg, now=1.0).rule_name == "emoji_spam"

    # Anti-spam
    for i in range(3):
        assert svc.check_message_rules(1, 18, f"msg {i}", 0, cfg, now=10.0 + i * 0.2) is None
    assert svc.check_message_rules(1, 18, "msg 4", 0, cfg, now=10.8).rule_name == "anti_spam"


def test_automod_join_rules() -> None:
    svc = AutoModService()
    cfg = _default_automod_cfg()
    now_dt = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)

    young_matches = svc.check_member_join(1, now_dt - timedelta(hours=2), cfg, now_dt=now_dt, now_mono=1.0)
    assert any(m.rule_name == "new_account_protection" for m in young_matches)

    for i in range(3):
        svc.check_member_join(1, now_dt - timedelta(days=30), cfg, now_dt=now_dt, now_mono=2.0 + i)
    raid_matches = svc.check_member_join(1, now_dt - timedelta(days=30), cfg, now_dt=now_dt, now_mono=4.5)
    assert any(m.rule_name == "raid_detection" for m in raid_matches)


@pytest.mark.asyncio
async def test_escalation_rule_selection_and_cog_loading(tmp_path: Path) -> None:
    db = Database(tmp_path / "test_bot.db")
    await db.connect()
    try:
        log_svc = LoggingService(db)
        pun_svc = PunishmentService(db, log_svc)
        rule1 = await pun_svc.select_rule(1, 1)
        rule3 = await pun_svc.select_rule(1, 3)
        assert rule1["action"] == "warn"
        assert rule3["action"] == "timeout"

        # Verify all 10 cogs load cleanly without syntax or import errors
        cfg = BotConfig(
            discord_token="dummy",
            dev_guild_id=None,
            database_path=tmp_path / "test_bot.db",
            log_level=20,
            log_file=tmp_path / "bot.log",
            default_role_ids={},
        )
        bot = ModerationBot(cfg)
        for ext in COGS:
            await bot.load_extension(ext)
        assert len(bot.cogs) == len(COGS)
        await bot.close()

        # Test intelligent scoring, decay, and duplicate incident prevention
        assert pun_svc.is_duplicate_incident(1, 50, "hash_abc", ttl_seconds=10.0) is False
        assert pun_svc.is_duplicate_incident(1, 50, "hash_abc", ttl_seconds=10.0) is True
        score1, total1 = await db.update_member_score(1, 50, 2.0, decay_hours=24)
        assert score1 == 2.0 and total1 == 1

        # Test appeals & raid events
        appeal = await db.create_appeal(1, 50, "False positive", case_id=1)
        assert appeal["status"] == "pending"
        await db.create_raid_event(1, 7, "2020-01-01T00:00:00+00:00", "Join spike")
        assert len(await db.get_due_raid_lockdowns("2025-01-01T00:00:00+00:00")) == 1
    finally:
        await db.close()
