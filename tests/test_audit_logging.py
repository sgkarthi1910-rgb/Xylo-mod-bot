"""Tests for comprehensive audit logging, listeners, /modlogs queries, CSV export, and backups."""

import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bot"))

from config import BotConfig
from main import COGS, ModerationBot


@pytest.mark.asyncio
async def test_audit_listeners_and_modlogs_persistence(tmp_path: Path) -> None:
    db_path = tmp_path / "audit_test.db"
    cfg = BotConfig(
        discord_token="dummy",
        dev_guild_id=None,
        database_path=db_path,
        log_level=20,
        log_file=tmp_path / "audit_test.log",
        default_role_ids={},
    )
    bot = ModerationBot(cfg)
    await bot.db.connect()
    for ext in COGS:
        await bot.load_extension(ext)

    audit_cog = bot.get_cog("Audit Logging")
    modlogs_cog = bot.get_cog("Activity & Audit ModLogs")
    assert audit_cog is not None and modlogs_cog is not None

    guild = MagicMock(spec=discord.Guild)
    guild.id = 777
    guild.name = "Audit Guild"
    guild.owner_id = 1
    guild.me = None
    guild.get_channel = MagicMock(return_value=None)

    channel = MagicMock(spec=discord.TextChannel)
    channel.id = 888
    channel.name = "general"
    channel.guild = guild

    author = MagicMock(spec=discord.Member)
    author.id = 42
    author.bot = False
    author.roles = []
    author.created_at = datetime(2023, 1, 1, tzinfo=timezone.utc)
    author.guild = guild
    author.guild_permissions = discord.Permissions.all()

    try:
        # 1. Message edit listener
        before_msg = MagicMock(spec=discord.Message)
        before_msg.guild = guild
        before_msg.author = author
        before_msg.channel = channel
        before_msg.id = 10001
        before_msg.content = "original text"
        before_msg.pinned = False
        before_msg.created_at = datetime(2026, 1, 1, tzinfo=timezone.utc)

        after_msg = MagicMock(spec=discord.Message)
        after_msg.guild = guild
        after_msg.author = author
        after_msg.channel = channel
        after_msg.id = 10001
        after_msg.content = "updated text"
        after_msg.pinned = False
        after_msg.edited_at = datetime(2026, 1, 1, 0, 1, tzinfo=timezone.utc)

        await audit_cog.on_message_edit(before_msg, after_msg)

        # 2. Uncached message delete listener
        raw_del = SimpleNamespace(guild_id=777, channel_id=888, message_id=10002, cached_message=None)
        bot.get_guild = MagicMock(return_value=guild)
        await audit_cog.on_raw_message_delete(raw_del)

        # 3. Member join & voice join
        await audit_cog.on_member_join(author)
        vs_before = SimpleNamespace(channel=None, self_mute=False, self_deaf=False, mute=False, deaf=False, self_video=False, self_stream=False)
        vc = SimpleNamespace(id=999, name="Lounge")
        vs_after = SimpleNamespace(channel=vc, self_mute=False, self_deaf=False, mute=False, deaf=False, self_video=False, self_stream=False)
        await audit_cog.on_voice_state_update(author, vs_before, vs_after)

        # 4. Role create & channel create
        role = SimpleNamespace(id=300, name="VIP", color=discord.Color.gold(), position=5, guild=guild)
        await audit_cog.on_guild_role_create(role)
        await audit_cog.on_guild_channel_create(
            SimpleNamespace(id=889, name="announcements", type=SimpleNamespace(name="text"), category=None, guild=guild)
        )

        # 5. Query activity_logs across categories
        all_rows = await bot.db.query_activity_logs(777, category="all", limit=50)
        assert len(all_rows) >= 6
        msg_rows = await bot.db.query_activity_logs(777, category="messages", message_id=10001)
        assert len(msg_rows) == 1
        assert msg_rows[0]["before_state"] == "original text"
        assert msg_rows[0]["after_state"] == "updated text"

        # 6. Test /modlogs export & backup
        ix = MagicMock(spec=discord.Interaction)
        ix.guild = guild
        ix.user = author
        ix.response = MagicMock()
        ix.response.defer = AsyncMock()
        ix.followup = MagicMock()
        ix.followup.send = AsyncMock()
        await modlogs_cog.export.callback(modlogs_cog, ix, "all", None, 100)
        ix.followup.send.assert_awaited()

        backup_file = await bot.db.backup_database(tmp_path / "backup.db")
        assert backup_file.exists()
    finally:
        await bot.close()

    # 7. Simulate restart and verify persistence
    bot2 = ModerationBot(cfg)
    await bot2.db.connect()
    try:
        persisted = await bot2.db.query_activity_logs(777, category="all", limit=50)
        assert len(persisted) >= 6
    finally:
        await bot2.close()
