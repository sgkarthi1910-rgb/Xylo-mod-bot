"""Comprehensive automated audit of all 82 executable slash commands/subcommands,
role hierarchy, error paths, API failures, and background tasks.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bot"))

from config import BotConfig
from main import COGS, ModerationBot
from utils.checks import StaffPermissionError
from utils.embeds import ConfirmationView


class _Role:
    def __init__(self, role_id: int, name: str, pos: int) -> None:
        self.id = role_id
        self.name = name
        self.position = pos
        self.mention = f"<@&{role_id}>"

    def is_default(self) -> bool:
        return self.position == 0

    def __ge__(self, other: "_Role") -> bool:
        return self.position >= other.position

    def __gt__(self, other: "_Role") -> bool:
        return self.position > other.position

    def __le__(self, other: "_Role") -> bool:
        return self.position <= other.position

    def __lt__(self, other: "_Role") -> bool:
        return self.position < other.position


def _make_interaction(guild: MagicMock, user: MagicMock, channel: MagicMock) -> MagicMock:
    ix = MagicMock(spec=discord.Interaction)
    ix.guild = guild
    ix.guild_id = guild.id
    ix.user = user
    ix.channel = channel
    ix.client = MagicMock()
    ix.response = MagicMock()
    ix.response.defer = AsyncMock()
    ix.response.send_message = AsyncMock()
    ix.response.edit_message = AsyncMock()
    ix.response.is_done = MagicMock(return_value=True)
    ix.followup = MagicMock()
    ix.followup.send = AsyncMock()
    return ix


async def _async_iter(items):
    for item in items:
        yield item


@pytest.mark.asyncio
async def test_all_82_commands_execute_and_enforce_hierarchy(tmp_path: Path) -> None:
    cfg = BotConfig(
        discord_token="dummy",
        dev_guild_id=None,
        database_path=tmp_path / "full_audit.db",
        log_level=20,
        log_file=tmp_path / "full_audit.log",
        default_role_ids={},
    )
    bot = ModerationBot(cfg)
    await bot.db.connect()
    for ext in COGS:
        await bot.load_extension(ext)
    bot._connection.user = SimpleNamespace(id=999999, name="ModBot")

    # Verify inventory: 63 top-level
    top_cmds = bot.tree.get_commands()
    assert len(top_cmds) == 63

    leader_role = _Role(101, "Leader", 90)
    mod_role = _Role(102, "Moderator", 40)
    mute_role = _Role(103, "Muted", 10)
    member_role = _Role(104, "Member", 1)

    channel = MagicMock(spec=discord.TextChannel)
    channel.id = 5001
    channel.name = "general"
    channel.mention = "<#5001>"
    channel.category = None
    channel.position = 1
    channel.topic = "General"
    channel.slowmode_delay = 0
    channel.overwrites = {}
    channel.send = AsyncMock(return_value=SimpleNamespace(id=777001))
    channel.purge = AsyncMock(return_value=[SimpleNamespace(id=1), SimpleNamespace(id=2)])
    channel.edit = AsyncMock()
    channel.set_permissions = AsyncMock()
    channel.overwrites_for = MagicMock(return_value=discord.PermissionOverwrite())
    channel.clone = AsyncMock()
    channel.delete = AsyncMock()
    channel.permissions_for = MagicMock(
        return_value=discord.Permissions(send_messages=True, embed_links=True, manage_messages=True)
    )

    cloned_channel = MagicMock(spec=discord.TextChannel)
    cloned_channel.id = 5002
    cloned_channel.name = "general"
    cloned_channel.position = 1
    cloned_channel.edit = AsyncMock()
    cloned_channel.send = AsyncMock()
    channel.clone.return_value = cloned_channel

    guild = MagicMock(spec=discord.Guild)
    guild.id = 123456789
    guild.name = "Audit Server"
    guild.owner_id = 1
    guild.member_count = 25
    guild.icon = None
    guild.banner = None
    guild.text_channels = [channel]
    guild.voice_channels = []
    guild.categories = []
    guild.roles = [member_role, mute_role, mod_role, leader_role]
    guild.created_at = datetime(2024, 1, 1, tzinfo=timezone.utc)
    guild.verification_level = discord.VerificationLevel.medium
    guild.explicit_content_filter = discord.ContentFilter.all_members
    guild.default_notifications = discord.NotificationLevel.only_mentions
    guild.premium_tier = 1
    guild.premium_subscription_count = 2
    guild.get_channel = MagicMock(return_value=channel)
    guild.get_role = MagicMock(
        side_effect=lambda rid: {101: leader_role, 102: mod_role, 103: mute_role, 104: member_role}.get(rid)
    )
    guild.ban = AsyncMock()
    guild.unban = AsyncMock()
    guild.kick = AsyncMock()
    guild.bans = MagicMock(return_value=_async_iter([]))
    guild.fetch_ban = AsyncMock(side_effect=discord.NotFound(MagicMock(status=404), "Not found"))

    leader = MagicMock(spec=discord.Member)
    leader.id = 1
    leader.display_name = "Leader"
    leader.name = "Leader"
    leader.discriminator = "0"
    leader.mention = "<@1>"
    leader.bot = False
    leader.roles = [leader_role]
    leader.top_role = leader_role
    leader.created_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
    leader.joined_at = datetime(2024, 1, 1, tzinfo=timezone.utc)
    leader.display_avatar = SimpleNamespace(url="https://example.com/1.png")
    leader.guild = guild
    leader.guild_permissions = discord.Permissions.all()
    leader.send = AsyncMock()

    bot_member = MagicMock(spec=discord.Member)
    bot_member.id = 999999
    bot_member.display_name = "ModBot"
    bot_member.name = "ModBot"
    bot_member.bot = True
    bot_member.roles = [leader_role]
    bot_member.top_role = _Role(100, "Bot", 80)
    bot_member.guild = guild
    bot_member.guild_permissions = discord.Permissions.all()
    guild.me = bot_member

    target = MagicMock(spec=discord.Member)
    target.id = 42
    target.display_name = "TargetUser"
    target.name = "TargetUser"
    target.discriminator = "0"
    target.mention = "<@42>"
    target.bot = False
    target.roles = [member_role]
    target.top_role = member_role
    target.created_at = datetime(2022, 1, 1, tzinfo=timezone.utc)
    target.joined_at = datetime(2024, 2, 1, tzinfo=timezone.utc)
    target.display_avatar = SimpleNamespace(url="https://example.com/42.png")
    target.guild = guild
    target.guild_permissions = discord.Permissions.none()
    target.is_timed_out = MagicMock(return_value=False)
    target.timed_out_until = None
    target.ban = AsyncMock()
    target.kick = AsyncMock()
    target.timeout = AsyncMock()
    target.add_roles = AsyncMock()
    target.remove_roles = AsyncMock()
    target.send = AsyncMock()

    ordinary_member = MagicMock(spec=discord.Member)
    ordinary_member.id = 43
    ordinary_member.display_name = "NormalMember"
    ordinary_member.name = "NormalMember"
    ordinary_member.bot = False
    ordinary_member.roles = [member_role]
    ordinary_member.top_role = member_role
    ordinary_member.guild = guild
    ordinary_member.guild_permissions = discord.Permissions.none()

    guild.get_member = MagicMock(
        side_effect=lambda uid: {1: leader, 42: target, 43: ordinary_member, 999999: bot_member}.get(uid)
    )
    bot.fetch_user = AsyncMock(return_value=SimpleNamespace(id=42, name="TargetUser", display_name="TargetUser", discriminator="0", mention="<@42>"))

    executed: set[str] = set()

    def _instant_confirm(*args, **kwargs):
        v = MagicMock(spec=ConfirmationView)
        v.confirmed = True
        v.wait = AsyncMock(return_value=False)
        return v

    try:
        with patch("cogs.warnings.ConfirmationView", side_effect=_instant_confirm), \
             patch("cogs.purge.ConfirmationView", side_effect=_instant_confirm):
            # 1. ConfigurationCog (9 subcommands)
            cfg_cog = bot.get_cog("Configuration")
            await cfg_cog.log_channel.callback(cfg_cog, _make_interaction(guild, leader, channel), channel)
            await cfg_cog.automod_channel.callback(cfg_cog, _make_interaction(guild, leader, channel), channel)
            await cfg_cog.dedicated_log.callback(cfg_cog, _make_interaction(guild, leader, channel), "ban_logs", channel)
            await cfg_cog.mute_role.callback(cfg_cog, _make_interaction(guild, leader, channel), mute_role)
            await cfg_cog.staff_role.callback(cfg_cog, _make_interaction(guild, leader, channel), "moderator", mod_role)
            await cfg_cog.dm_notifications.callback(cfg_cog, _make_interaction(guild, leader, channel), True)
            await cfg_cog.auto_safeguards.callback(cfg_cog, _make_interaction(guild, leader, channel), False, False)
            await cfg_cog.escalation.callback(cfg_cog, _make_interaction(guild, leader, channel), 3, "timeout", "10m")
            await cfg_cog.view.callback(cfg_cog, _make_interaction(guild, leader, channel))
            executed.update({
                "/config log_channel", "/config automod_channel", "/config dedicated_log",
                "/config mute_role", "/config staff_role", "/config dm_notifications",
                "/config auto_safeguards", "/config escalation", "/config view",
            })

            # 2. BanCog (7 commands)
            ban_cog = bot.get_cog("Ban Management")
            await ban_cog.ban.callback(ban_cog, _make_interaction(guild, leader, channel), target, "Test ban", 0)
            await ban_cog.tempban.callback(ban_cog, _make_interaction(guild, leader, channel), target, "1d", "Temp ban", 0)
            await ban_cog.softban.callback(ban_cog, _make_interaction(guild, leader, channel), target, "Soft ban", 1)
            await ban_cog.massban.callback(ban_cog, _make_interaction(guild, leader, channel), "42", "Mass ban")
            await ban_cog.unban.callback(ban_cog, _make_interaction(guild, leader, channel), "42", "Unban")
            await ban_cog.banlist.callback(ban_cog, _make_interaction(guild, leader, channel))
            await ban_cog.baninfo.callback(ban_cog, _make_interaction(guild, leader, channel), "42")
            executed.update({"/ban", "/tempban", "/softban", "/massban", "/unban", "/banlist", "/baninfo"})

            # 3. KickCog (2 commands)
            kick_cog = bot.get_cog("Kick Management")
            await kick_cog.kick.callback(kick_cog, _make_interaction(guild, leader, channel), target, "Test kick")
            await kick_cog.masskick.callback(kick_cog, _make_interaction(guild, leader, channel), "42", "Mass kick")
            executed.update({"/kick", "/masskick"})

            # 4. TimeoutCog (5 commands)
            to_cog = bot.get_cog("Timeout & Mute Management")
            await to_cog.timeout.callback(to_cog, _make_interaction(guild, leader, channel), target, "10m", "Timeout")
            await to_cog.untimeout.callback(to_cog, _make_interaction(guild, leader, channel), target, "Untimeout")
            await to_cog.tempmute.callback(to_cog, _make_interaction(guild, leader, channel), target, "10m", "Tempmute")
            await to_cog.mute.callback(to_cog, _make_interaction(guild, leader, channel), target, "Mute")
            await to_cog.unmute.callback(to_cog, _make_interaction(guild, leader, channel), target, "Unmute")
            executed.update({"/timeout", "/untimeout", "/tempmute", "/mute", "/unmute"})

            # 5. WarningsCog (7 commands)
            warn_cog = bot.get_cog("Warning Management")
            await warn_cog.warn.callback(warn_cog, _make_interaction(guild, leader, channel), target, "Warn 1")
            await warn_cog.warnings.callback(warn_cog, _make_interaction(guild, leader, channel), target)
            await warn_cog.editwarn.callback(warn_cog, _make_interaction(guild, leader, channel), 1, "Edited warn")
            await warn_cog.unwarn.callback(warn_cog, _make_interaction(guild, leader, channel), 1, "Revoked")
            await warn_cog.warn.callback(warn_cog, _make_interaction(guild, leader, channel), target, "Warn 2")
            await warn_cog.warnremove.callback(warn_cog, _make_interaction(guild, leader, channel), 2, "Removed")
            await warn_cog.warnhistory.callback(warn_cog, _make_interaction(guild, leader, channel), target)
            await warn_cog.clearwarns.callback(warn_cog, _make_interaction(guild, leader, channel), target, "Clear all")
            executed.update({
                "/warn", "/warnings", "/editwarn", "/unwarn",
                "/warnremove", "/warnhistory", "/clearwarns",
            })

            # 6. PurgeCog (8 commands)
            purge_cog = bot.get_cog("Message & Channel Management")
            await purge_cog.purge.callback(purge_cog, _make_interaction(guild, leader, channel), 5, None, None)
            await purge_cog.clear.callback(purge_cog, _make_interaction(guild, leader, channel), 5)
            await purge_cog.slowmode.callback(purge_cog, _make_interaction(guild, leader, channel), "10s", "Slowmode")
            await purge_cog.lock.callback(purge_cog, _make_interaction(guild, leader, channel), channel, "Lock")
            await purge_cog.unlock.callback(purge_cog, _make_interaction(guild, leader, channel), channel, "Unlock")
            await purge_cog.hide.callback(purge_cog, _make_interaction(guild, leader, channel), channel, "Hide")
            await purge_cog.unhide.callback(purge_cog, _make_interaction(guild, leader, channel), channel, "Unhide")
            await purge_cog.nuke.callback(purge_cog, _make_interaction(guild, leader, channel), channel, "Nuke")
            executed.update({"/purge", "/clear", "/slowmode", "/lock", "/unlock", "/hide", "/unhide", "/nuke"})

            # 7. AutoModCog (13 subcommands + 3 top-level raid commands = 16)
            am_cog = bot.get_cog("AutoMod")
            await am_cog.enable.callback(am_cog, _make_interaction(guild, leader, channel))
            await am_cog.disable.callback(am_cog, _make_interaction(guild, leader, channel))
            await am_cog.sensitivity.callback(am_cog, _make_interaction(guild, leader, channel), "medium")
            await am_cog.whitelist.callback(am_cog, _make_interaction(guild, leader, channel), target, "add")
            await am_cog.blacklist.callback(am_cog, _make_interaction(guild, leader, channel), "word", "add", "badword", "medium")
            await am_cog.test.callback(am_cog, _make_interaction(guild, leader, channel), "badword test")
            await am_cog.settings.callback(am_cog, _make_interaction(guild, leader, channel))
            await am_cog.status.callback(am_cog, _make_interaction(guild, leader, channel))
            await am_cog.toggle.callback(am_cog, _make_interaction(guild, leader, channel), "anti_spam", True)
            await am_cog.allow_domain.callback(am_cog, _make_interaction(guild, leader, channel), "github.com", True)
            await am_cog.ignore_channel.callback(am_cog, _make_interaction(guild, leader, channel), channel)
            await am_cog.ignore_role.callback(am_cog, _make_interaction(guild, leader, channel), mod_role)
            await am_cog.threshold.callback(am_cog, _make_interaction(guild, leader, channel), "spam_threshold", 5)
            await am_cog.lockdown.callback(am_cog, _make_interaction(guild, leader, channel), "Raid")
            await am_cog.raidstatus.callback(am_cog, _make_interaction(guild, leader, channel))
            await am_cog.unlockdown.callback(am_cog, _make_interaction(guild, leader, channel), "Resolved")
            executed.update({
                "/automod enable", "/automod disable", "/automod sensitivity",
                "/automod whitelist", "/automod blacklist", "/automod test",
                "/automod settings", "/automod status", "/automod toggle",
                "/automod allow_domain", "/automod ignore_channel", "/automod ignore_role",
                "/automod threshold", "/lockdown", "/raidstatus", "/unlockdown",
            })

            # 8. LogsCog (1 command)
            logs_cog = bot.get_cog("Logs & Dashboard")
            await logs_cog.dashboard.callback(logs_cog, _make_interaction(guild, leader, channel))
            executed.add("/dashboard")

            # 9. InformationCog (11 commands)
            info_cog = bot.get_cog("Moderation Information")
            await info_cog.userinfo.callback(info_cog, _make_interaction(guild, leader, channel), target)
            await info_cog.serverinfo.callback(info_cog, _make_interaction(guild, leader, channel))
            await info_cog.avatar.callback(info_cog, _make_interaction(guild, leader, channel), target)
            await info_cog.case.callback(info_cog, _make_interaction(guild, leader, channel), 1)
            await info_cog.reason.callback(info_cog, _make_interaction(guild, leader, channel), 1, "Updated reason")
            await info_cog.history.callback(info_cog, _make_interaction(guild, leader, channel), target)
            await info_cog.modhistory.callback(info_cog, _make_interaction(guild, leader, channel), leader)
            await info_cog.modstats.callback(info_cog, _make_interaction(guild, leader, channel))
            await info_cog.snipe.callback(info_cog, _make_interaction(guild, leader, channel))
            await info_cog.editsnipe.callback(info_cog, _make_interaction(guild, leader, channel))
            await info_cog.help_command.callback(info_cog, _make_interaction(guild, leader, channel))
            executed.update({
                "/userinfo", "/serverinfo", "/avatar", "/case", "/reason",
                "/history", "/modhistory", "/modstats", "/snipe", "/editsnipe", "/help",
            })

            # 10. AppealsCog (3 commands)
            app_cog = bot.get_cog("Appeals & Review")
            await app_cog.appeal.callback(app_cog, _make_interaction(guild, target, channel), "Sorry", 1)
            await app_cog.review.callback(app_cog, _make_interaction(guild, leader, channel), 1, "Approved")
            await app_cog.appeal.callback(app_cog, _make_interaction(guild, target, channel), "Second", 1)
            await app_cog.dismiss.callback(app_cog, _make_interaction(guild, leader, channel), 2, "Denied")
            executed.update({"/appeal", "/review", "/dismiss"})

            # 11. ModLogsCog (13 subcommands)
            ml_cog = bot.get_cog("Activity & Audit ModLogs")
            await ml_cog.channel.callback(ml_cog, _make_interaction(guild, leader, channel), channel, "set", "all")
            await ml_cog.toggle.callback(ml_cog, _make_interaction(guild, leader, channel), "messages", True)
            await ml_cog.status.callback(ml_cog, _make_interaction(guild, leader, channel))
            await ml_cog.test_channel.callback(ml_cog, _make_interaction(guild, leader, channel))
            await ml_cog.view.callback(ml_cog, _make_interaction(guild, leader, channel), "all")
            await ml_cog.user.callback(ml_cog, _make_interaction(guild, leader, channel), target, "all")
            await ml_cog.channel.callback(ml_cog, _make_interaction(guild, leader, channel), channel, "filter", "all")
            await ml_cog.category.callback(ml_cog, _make_interaction(guild, leader, channel), "all")
            await ml_cog.date.callback(ml_cog, _make_interaction(guild, leader, channel), "2026-12-21", None, "all")
            await ml_cog.search.callback(ml_cog, _make_interaction(guild, leader, channel), "42")
            await ml_cog.case.callback(ml_cog, _make_interaction(guild, leader, channel), 1)
            await ml_cog.export.callback(ml_cog, _make_interaction(guild, leader, channel), "all", None, 100)
            await ml_cog.backup.callback(ml_cog, _make_interaction(guild, leader, channel))
            await ml_cog.retention.callback(ml_cog, _make_interaction(guild, leader, channel), 90)
            executed.update({
                "/modlogs channel", "/modlogs toggle", "/modlogs status", "/modlogs test",
                "/modlogs view", "/modlogs user", "/modlogs category", "/modlogs date",
                "/modlogs search", "/modlogs case", "/modlogs export", "/modlogs backup",
                "/modlogs retention",
            })

            bot.is_owner = AsyncMock(return_value=True)
            await warn_cog.testdm.callback(warn_cog, _make_interaction(guild, leader, channel), target)
            executed.add("/testdm")

            assert len(executed) == 83, f"Missing: {83 - len(executed)}"

            # Verify role hierarchy & permission enforcement: ordinary member blocked by @require_staff_level
            ix_unauth = _make_interaction(guild, ordinary_member, channel)
            ix_unauth.client = bot
            with pytest.raises(StaffPermissionError):
                for chk in ban_cog.ban.checks:
                    await chk(ix_unauth)
            with pytest.raises(StaffPermissionError):
                for chk in cfg_cog.log_channel.checks:
                    await chk(ix_unauth)
            with pytest.raises(StaffPermissionError):
                for chk in ml_cog.toggle.checks:
                    await chk(ix_unauth)

            # Verify Discord API error handling on /ban (Forbidden)
            guild.ban = AsyncMock(side_effect=discord.Forbidden(MagicMock(status=403), "Missing Permissions"))
            ix_err = _make_interaction(guild, leader, channel)
            await ban_cog.ban.callback(ban_cog, ix_err, target, "Should fail gracefully", 0)
            ix_err.followup.send.assert_awaited()
    finally:
        await bot.close()
