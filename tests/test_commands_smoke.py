"""Smoke tests invoking slash command callbacks across all cogs."""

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


def _make_mock_interaction(guild: MagicMock, user: MagicMock, channel: MagicMock) -> MagicMock:
    interaction = MagicMock(spec=discord.Interaction)
    interaction.guild = guild
    interaction.user = user
    interaction.channel = channel
    interaction.response = MagicMock()
    interaction.response.defer = AsyncMock()
    interaction.response.send_message = AsyncMock()
    interaction.response.is_done = MagicMock(return_value=True)
    interaction.followup = MagicMock()
    interaction.followup.send = AsyncMock()
    return interaction


@pytest.mark.asyncio
async def test_slash_commands_execute_cleanly(tmp_path: Path) -> None:
    cfg = BotConfig(
        discord_token="dummy",
        dev_guild_id=None,
        database_path=tmp_path / "smoke.db",
        log_level=20,
        log_file=tmp_path / "smoke.log",
        default_role_ids={},
    )
    bot = ModerationBot(cfg)
    await bot.db.connect()
    for ext in COGS:
        await bot.load_extension(ext)

    guild = MagicMock(spec=discord.Guild)
    guild.id = 123456
    guild.name = "Test Guild"
    guild.owner_id = 1
    guild.member_count = 10
    guild.icon = None
    guild.text_channels = []
    guild.voice_channels = []
    guild.roles = []
    guild.created_at = datetime(2024, 1, 1, tzinfo=timezone.utc)
    guild.get_channel = MagicMock(return_value=None)

    owner_member = MagicMock(spec=discord.Member)
    owner_member.id = 1
    owner_member.display_name = "Owner"
    owner_member.name = "Owner"
    owner_member.discriminator = "0"
    owner_member.bot = False
    owner_member.roles = []
    owner_member.created_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
    owner_member.joined_at = datetime(2024, 1, 1, tzinfo=timezone.utc)
    owner_member.display_avatar = SimpleNamespace(url="https://example.com/avatar.png")
    owner_member.guild = guild
    owner_member.guild_permissions = discord.Permissions.all()

    target_member = MagicMock(spec=discord.Member)
    target_member.id = 2
    target_member.display_name = "TargetUser"
    target_member.name = "TargetUser"
    target_member.discriminator = "0"
    target_member.bot = False
    target_member.roles = []
    target_member.created_at = datetime(2022, 1, 1, tzinfo=timezone.utc)
    target_member.joined_at = datetime(2024, 2, 1, tzinfo=timezone.utc)
    target_member.display_avatar = SimpleNamespace(url="https://example.com/avatar2.png")
    target_member.guild = guild
    target_member.guild_permissions = discord.Permissions.none()
    target_member.send = AsyncMock()

    class _Role:
        def __init__(self, pos: int) -> None:
            self.position = pos
        def __ge__(self, other: "_Role") -> bool:
            return self.position >= other.position

    target_member.top_role = _Role(1)
    owner_member.top_role = _Role(99)

    guild.get_member = MagicMock(side_effect=lambda uid: owner_member if uid == 1 else target_member)
    guild.me = owner_member

    channel = MagicMock(spec=discord.TextChannel)
    channel.id = 555

    try:
        info_cog = bot.get_cog("Moderation Information")
        warn_cog = bot.get_cog("Warning Management")
        automod_cog = bot.get_cog("AutoMod")
        logs_cog = bot.get_cog("Logs & Dashboard")
        config_cog = bot.get_cog("Configuration")
        appeals_cog = bot.get_cog("Appeals & Review")

        assert info_cog and warn_cog and automod_cog and logs_cog and config_cog and appeals_cog

        # 1. Information commands
        ix = _make_mock_interaction(guild, owner_member, channel)
        await info_cog.userinfo.callback(info_cog, ix, target_member)
        ix.followup.send.assert_awaited()

        ix = _make_mock_interaction(guild, owner_member, channel)
        await info_cog.serverinfo.callback(info_cog, ix)
        ix.response.send_message.assert_awaited()

        ix = _make_mock_interaction(guild, owner_member, channel)
        await info_cog.help_command.callback(info_cog, ix)
        ix.response.send_message.assert_awaited()

        ix = _make_mock_interaction(guild, owner_member, channel)
        await info_cog.modstats.callback(info_cog, ix)
        ix.followup.send.assert_awaited()

        ix = _make_mock_interaction(guild, owner_member, channel)
        await info_cog.avatar.callback(info_cog, ix, target_member)
        ix.response.send_message.assert_awaited()

        ix = _make_mock_interaction(guild, owner_member, channel)
        await info_cog.snipe.callback(info_cog, ix)
        ix.response.send_message.assert_awaited()

        ix = _make_mock_interaction(guild, owner_member, channel)
        await info_cog.editsnipe.callback(info_cog, ix)
        ix.response.send_message.assert_awaited()

        # 2. Warnings & warnremove
        ix = _make_mock_interaction(guild, owner_member, channel)
        await warn_cog.warn.callback(warn_cog, ix, target_member, "Test warning")
        ix.followup.send.assert_awaited()

        ix = _make_mock_interaction(guild, owner_member, channel)
        await warn_cog.warnings.callback(warn_cog, ix, target_member)
        ix.followup.send.assert_awaited()

        ix = _make_mock_interaction(guild, owner_member, channel)
        await warn_cog.warnremove.callback(warn_cog, ix, 1, "Removed")
        ix.followup.send.assert_awaited()

        # 3. Appeals
        ix = _make_mock_interaction(guild, target_member, channel)
        await appeals_cog.appeal.callback(appeals_cog, ix, "Mistake", 1)
        ix.response.defer.assert_awaited_once_with(ephemeral=True)
        ix.followup.send.assert_awaited()

        ix = _make_mock_interaction(guild, owner_member, channel)
        await appeals_cog.review.callback(appeals_cog, ix, 1, "Approved")
        ix.followup.send.assert_awaited()

        # 4. AutoMod, Logs & Config
        ix = _make_mock_interaction(guild, owner_member, channel)
        await automod_cog.test.callback(automod_cog, ix, "Join discord.gg/test123")
        ix.followup.send.assert_awaited()

        ix = _make_mock_interaction(guild, owner_member, channel)
        await automod_cog.raidstatus.callback(automod_cog, ix)
        ix.followup.send.assert_awaited()

        ix = _make_mock_interaction(guild, owner_member, channel)
        await logs_cog.dashboard.callback(logs_cog, ix)
        ix.followup.send.assert_awaited()

        ix = _make_mock_interaction(guild, owner_member, channel)
        await config_cog.view.callback(config_cog, ix)
        ix.followup.send.assert_awaited()

        ix = _make_mock_interaction(guild, owner_member, channel)
        await config_cog.log_channel.callback(config_cog, ix, channel)
        ix.followup.send.assert_awaited()
    finally:
        await bot.close()


@pytest.mark.asyncio
async def test_command_registration_dedup_and_sync(tmp_path: Path) -> None:
    cfg = BotConfig(
        discord_token="dummy",
        dev_guild_id=None,
        database_path=tmp_path / "sync_test.db",
        log_level=20,
        log_file=tmp_path / "sync_test.log",
        default_role_ids={},
    )
    bot = ModerationBot(cfg)
    await bot.db.connect()
    try:
        loaded, failed = await bot._load_extensions()
        assert len(loaded) == len(COGS)
        assert failed == {}

        # Calling _load_extensions again must not duplicate cogs or commands
        loaded_again, failed_again = await bot._load_extensions()
        assert len(loaded_again) == len(COGS)
        assert failed_again == {}

        summary = bot._audit_and_deduplicate_commands()
        assert summary["top_level"] == 62
        assert summary["duplicates"] == 0

        # Global sync: when remote matches local, tree.sync() should be skipped
        local_cmds = bot.tree.get_commands(guild=None)
        remote_matching = []
        for cmd in local_cmds:
            d = cmd.to_dict(bot.tree)
            remote_mock = MagicMock(spec=discord.app_commands.AppCommand)
            remote_mock.to_dict.return_value = d
            remote_matching.append(remote_mock)

        bot.tree.fetch_commands = AsyncMock(return_value=remote_matching)
        bot.tree.sync = AsyncMock(return_value=remote_matching)
        await bot._sync_commands()
        bot.tree.sync.assert_not_awaited()

        # Global sync: when remote differs, tree.sync() should be called once
        bot.tree.fetch_commands = AsyncMock(return_value=[])
        await bot._sync_commands()
        bot.tree.sync.assert_awaited_once_with()
    finally:
        await bot.close()


@pytest.mark.asyncio
async def test_dev_guild_sync_clears_conflicting_global_commands(tmp_path: Path) -> None:
    cfg = BotConfig(
        discord_token="dummy",
        dev_guild_id=987654321,
        database_path=tmp_path / "guild_sync.db",
        log_level=20,
        log_file=tmp_path / "guild_sync.log",
        default_role_ids={},
    )
    bot = ModerationBot(cfg)
    await bot.db.connect()
    try:
        await bot._load_extensions()
        bot._audit_and_deduplicate_commands()

        stale_global = MagicMock(spec=discord.app_commands.AppCommand)
        stale_global.to_dict.return_value = {"name": "ban", "type": 1, "description": "old", "options": []}

        async def fake_fetch(guild=None):
            return [stale_global] if guild is None else []

        bot.tree.fetch_commands = AsyncMock(side_effect=fake_fetch)
        bot.tree.sync = AsyncMock(return_value=[])

        await bot._sync_commands()
        # First sync() clears global commands, second sync(guild=...) syncs guild commands
        assert bot.tree.sync.await_count == 2
        assert bot.tree.get_commands(guild=None) == []
        assert len(bot.tree.get_commands(guild=discord.Object(id=987654321))) == 62
    finally:
        await bot.close()

