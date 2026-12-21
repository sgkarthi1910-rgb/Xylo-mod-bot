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


@pytest.mark.asyncio
async def test_blacklist_multiword_paragraph_and_warning_counts(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock
    import discord

    svc = AutoModService()
    cfg = _default_automod_cfg()
    cfg["bad_words_list"] = ["word1", "word2", "word3", "word4", "word5", "ass", "bad phrase", "bad"]

    # 1. One blacklisted word
    m1 = svc.check_message_rules(1, 100, "Hello word1!", 0, cfg, now=1.0)
    assert m1 is not None and m1.violation_count == 1

    # 2. Two different blacklisted words in one sentence
    m2 = svc.check_message_rules(1, 101, "This has word1 and word2 in it.", 0, cfg, now=1.0)
    assert m2 is not None and m2.violation_count == 2

    # 3. Five different blacklisted words in a paragraph
    para = (
        "First sentence has word1. Second sentence mentions word2, word3! "
        "Third sentence adds word4 and finishes with word5."
    )
    m3 = svc.check_message_rules(1, 102, para, 0, cfg, now=1.0)
    assert m3 is not None and m3.violation_count == 5

    # 4. Same blacklisted word repeated three times
    m4 = svc.check_message_rules(1, 103, "word1 word1 word1", 0, cfg, now=1.0)
    assert m4 is not None and m4.violation_count == 3

    # 5. Uppercase and lowercase variations
    m5 = svc.check_message_rules(1, 104, "WORD1 and Word2 and wOrD3", 0, cfg, now=1.0)
    assert m5 is not None and m5.violation_count == 3

    # 6. Words separated by punctuation
    m6 = svc.check_message_rules(1, 105, "word1,word2;word3!word4?", 0, cfg, now=1.0)
    assert m6 is not None and m6.violation_count == 4

    # 7. Blacklisted words inside unrelated longer words (must NOT trigger)
    m7 = svc.check_message_rules(1, 106, "The class went on the grass with a password.", 0, cfg, now=1.0)
    assert m7 is None

    # 8. Multi-word blacklist phrases (must not double-count 'bad' inside 'bad phrase')
    m8 = svc.check_message_rules(1, 107, "That was a bad phrase and word1.", 0, cfg, now=1.0)
    assert m8 is not None and m8.violation_count == 2

    # 9. Normal harmless messages
    m9 = svc.check_message_rules(1, 108, "Good morning everyone, hope you have a great day!", 0, cfg, now=1.0)
    assert m9 is None

    # 10. Consolidated warning count + rapid messages + duplicate event prevention
    bot_cfg = BotConfig(
        discord_token="dummy",
        dev_guild_id=None,
        database_path=tmp_path / "blacklist_warn.db",
        log_level=20,
        log_file=tmp_path / "blacklist_warn.log",
        default_role_ids={},
    )
    bot = ModerationBot(bot_cfg)
    await bot.db.connect()
    try:
        for ext in COGS:
            await bot.load_extension(ext)
        bot._connection.user = SimpleNamespace(id=999, name="ModBot")
        await bot.db.update_automod_config(
            1, bad_words_list=["word1", "word2", "word3"], confidence_threshold=0.5, auto_escalation=1
        )
        # Ensure escalation rule 1-5 stays 'warn' or test warning count directly
        guild = MagicMock(spec=discord.Guild)
        guild.id = 1
        guild.owner_id = 1
        guild.get_channel = MagicMock(return_value=None)

        member = MagicMock(spec=discord.Member)
        member.id = 555
        member.display_name = "Offender"
        member.name = "Offender"
        member.bot = False
        member.roles = []
        member.guild = guild
        member.guild_permissions = discord.Permissions.none()
        member.send = AsyncMock()
        member.timeout = AsyncMock()

        channel = MagicMock(spec=discord.TextChannel)
        channel.id = 200
        channel.name = "general"

        automod_cog = bot.get_cog("AutoMod")
        assert automod_cog is not None

        msg = MagicMock(spec=discord.Message)
        msg.id = 80001
        msg.guild = guild
        msg.channel = channel
        msg.author = member
        msg.content = "This is a sentence containing word1, word2 and word3."
        msg.mentions = []
        msg.role_mentions = []
        msg.mention_everyone = False
        msg.delete = AsyncMock()

        await automod_cog.on_message(msg)
        msg.delete.assert_awaited_once()

        # Re-processing the exact same message ID must be ignored (no duplicate warnings)
        await automod_cog.on_message(msg)

        warns = await bot.db.get_warnings(1, 555, active_only=True)
        # Score 2.0 * 3 = 6.0 -> triggers escalation (timeout), OR if rule is warn, 3 warnings.
        # Verify consolidated case was created in moderation_cases:
        cases = await bot.db.get_user_cases(1, 555)
        assert len(cases) == 1
        assert "3 blacklist violation(s)" in cases[0]["reason"]

        # Also verify 3 warnings are applied when escalation action is 'warn'
        member2 = MagicMock(spec=discord.Member)
        member2.id = 556
        member2.display_name = "Offender2"
        member2.name = "Offender2"
        member2.bot = False
        member2.roles = []
        member2.guild = guild
        member2.guild_permissions = discord.Permissions.none()
        member2.send = AsyncMock()
        await bot.db.execute("DELETE FROM punishment_escalation_rules WHERE guild_id = 1")
        await bot.db.execute(
            "INSERT INTO punishment_escalation_rules (guild_id, violation_count, action, duration_seconds) VALUES (1, 1, 'warn', NULL)"
        )
        await bot.punishment_service.apply_automod_escalation(
            guild=guild,
            member=member2,
            bot_user=bot.user,
            rule_name="bad_words",
            details="Detected 3 blacklist violation(s): word1, word2, word3.",
            category="abuse",
            severity="high",
            confidence=0.98,
            evidence="word1 word2 word3",
            incident_hash="unique_hash_556",
            channel=channel,
            violation_count=3,
            detected_terms=("word1", "word2", "word3"),
            message_deleted=True,
        )
        warns2 = await bot.db.get_warnings(1, 556, active_only=True)
        assert len(warns2) == 3
    finally:
        await bot.close()


@pytest.mark.asyncio
async def test_dm_delivery_and_failure_statuses_across_automod_and_manual_warn(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock
    import discord

    bot_cfg = BotConfig(
        discord_token="dummy",
        dev_guild_id=None,
        database_path=tmp_path / "dm_test.db",
        log_level=20,
        log_file=tmp_path / "dm_test.log",
        default_role_ids={},
    )
    bot = ModerationBot(bot_cfg)
    await bot.db.connect()
    try:
        for ext in COGS:
            await bot.load_extension(ext)
        bot._connection.user = SimpleNamespace(id=999, name="ModBot")

        modlog_ch = MagicMock(spec=discord.TextChannel)
        modlog_ch.id = 9100
        modlog_ch.send = AsyncMock(return_value=SimpleNamespace(id=777100))

        general_ch = MagicMock(spec=discord.TextChannel)
        general_ch.id = 9101
        general_ch.name = "general"
        general_ch.send = AsyncMock()

        guild = MagicMock(spec=discord.Guild)
        guild.id = 10
        guild.name = "DM Guild"
        guild.owner_id = 1
        guild.get_channel = MagicMock(side_effect=lambda cid: modlog_ch if cid == 9100 else general_ch)

        class _Role:
            def __init__(self, pos: int) -> None:
                self.position = pos
            def __ge__(self, other: "_Role") -> bool:
                return self.position >= other.position

        guild.me = MagicMock(spec=discord.Member)
        guild.me.id = 999
        guild.me.top_role = _Role(50)

        leader = MagicMock(spec=discord.Member)
        leader.id = 1
        leader.display_name = "Leader"
        leader.name = "Leader"
        leader.bot = False
        leader.roles = []
        leader.guild = guild
        leader.guild_permissions = discord.Permissions.all()
        leader.top_role = _Role(99)

        member = MagicMock(spec=discord.Member)
        member.id = 55
        member.display_name = "User55"
        member.name = "User55"
        member.mention = "<@55>"
        member.bot = False
        member.roles = []
        member.guild = guild
        member.guild_permissions = discord.Permissions.none()
        member.top_role = _Role(1)
        member.send = AsyncMock()
        member.timeout = AsyncMock()

        await bot.db.update_guild_config(10, mod_log_channel_id=9100, dm_notifications=1)
        await bot.db.update_automod_config(10, bad_words_list=["word1", "word2"], spam_threshold=3, spam_window_seconds=5)

        am_cog = bot.get_cog("AutoMod")
        warn_cog = bot.get_cog("Warning Management")

        # TEST 1 & 2: Single and multiple blacklisted words -> message deleted, DM SENT, modlog has DM SENT
        msg1 = MagicMock(spec=discord.Message)
        msg1.id = 101
        msg1.guild = guild
        msg1.channel = general_ch
        msg1.author = member
        msg1.content = "word1 and word2"
        msg1.mentions = []
        msg1.role_mentions = []
        msg1.mention_everyone = False
        msg1.delete = AsyncMock()
        await am_cog.on_message(msg1)
        msg1.delete.assert_awaited_once()
        member.send.assert_awaited_once()
        dm_embed = member.send.call_args.kwargs["embed"]
        assert "MODERATION WARNING" in dm_embed.title
        assert any(f.name == "Detected words" and "word1" in f.value for f in dm_embed.fields)
        assert any(f.name == "Warnings" for f in dm_embed.fields)
        log_embed = modlog_ch.send.call_args_list[-1].kwargs["embed"]
        assert any(f.name == "DM Status" and f.value == "DM SENT" for f in log_embed.fields)

        # TEST 3: Anti-spam -> moderation action + DM
        for idx in range(3):
            sp = MagicMock(spec=discord.Message)
            sp.id = 200 + idx
            sp.guild = guild
            sp.channel = general_ch
            sp.author = member
            sp.content = f"spam {idx}"
            sp.mentions = []
            sp.role_mentions = []
            sp.mention_everyone = False
            sp.delete = AsyncMock()
            await am_cog.on_message(sp)
        assert member.send.await_count >= 2

        # TEST 4: Manual /warn -> DM received
        ix = MagicMock(spec=discord.Interaction)
        ix.guild = guild
        ix.user = leader
        ix.channel = general_ch
        ix.response = MagicMock()
        ix.response.defer = AsyncMock()
        ix.followup = MagicMock()
        ix.followup.send = AsyncMock()
        prev_sends = member.send.await_count
        await warn_cog.warn.callback(warn_cog, ix, member, "Manual rule violation")
        assert member.send.await_count == prev_sends + 1

        # TEST 5: DMs disabled (Forbidden) -> moderation still works, modlog reports DM FAILED
        member.send = AsyncMock(side_effect=discord.Forbidden(MagicMock(status=403), "Cannot send messages to this user"))
        msg_closed = MagicMock(spec=discord.Message)
        msg_closed.id = 301
        msg_closed.guild = guild
        msg_closed.channel = general_ch
        msg_closed.author = member
        msg_closed.content = "word1"
        msg_closed.mentions = []
        msg_closed.role_mentions = []
        msg_closed.mention_everyone = False
        msg_closed.delete = AsyncMock()
        await am_cog.on_message(msg_closed)
        msg_closed.delete.assert_awaited_once()
        fail_embed = modlog_ch.send.call_args_list[-1].kwargs["embed"]
        assert any(f.name == "DM Status" and "DM FAILED — User DMs unavailable" in f.value for f in fail_embed.fields)

        # TEST D: /testdm owner-only diagnostic command
        member.send = AsyncMock(return_value=SimpleNamespace(id=888001))
        bot.is_owner = AsyncMock(return_value=False)
        ix_non_owner = MagicMock(spec=discord.Interaction)
        ix_non_owner.guild = guild
        ix_non_owner.user = member
        ix_non_owner.response = MagicMock()
        ix_non_owner.response.send_message = AsyncMock()
        await warn_cog.testdm.callback(warn_cog, ix_non_owner, member)
        ix_non_owner.response.send_message.assert_awaited_once()
        assert member.send.await_count == 0

        bot.is_owner = AsyncMock(return_value=True)
        ix_owner = MagicMock(spec=discord.Interaction)
        ix_owner.guild = guild
        ix_owner.user = leader
        ix_owner.response = MagicMock()
        ix_owner.response.defer = AsyncMock()
        ix_owner.followup = MagicMock()
        ix_owner.followup.send = AsyncMock()
        warns_before = await bot.db.get_warnings(guild.id, member.id, active_only=True)
        await warn_cog.testdm.callback(warn_cog, ix_owner, member)
        member.send.assert_awaited_once()
        warns_after = await bot.db.get_warnings(guild.id, member.id, active_only=True)
        assert len(warns_after) == len(warns_before)

        # TEST: send_moderation_dm rejects non-member/non-user objects cleanly
        from services.logging_service import send_moderation_dm
        bad_res = await send_moderation_dm(general_ch, dm_embed)  # type: ignore[arg-type]
        assert bad_res["success"] is False
        assert "UNEXPECTED_ERROR" in str(bad_res["error"])
    finally:
        await bot.close()
