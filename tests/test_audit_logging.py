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


@pytest.mark.asyncio
async def test_all_12_server_logging_scenarios_deliver_to_central_channel(tmp_path: Path) -> None:
    cfg = BotConfig(
        discord_token="dummy",
        dev_guild_id=None,
        database_path=tmp_path / "scenarios.db",
        log_level=20,
        log_file=tmp_path / "scenarios.log",
        default_role_ids={},
    )
    bot = ModerationBot(cfg)
    await bot.db.connect()
    for ext in COGS:
        await bot.load_extension(ext)

    audit_cog = bot.get_cog("Audit Logging")
    modlogs_cog = bot.get_cog("Activity & Audit ModLogs")
    warn_cog = bot.get_cog("Warning Management")
    assert audit_cog is not None and modlogs_cog is not None and warn_cog is not None

    server_logs_ch = MagicMock(spec=discord.TextChannel)
    server_logs_ch.id = 9001
    server_logs_ch.name = "server-logs"
    server_logs_ch.send = AsyncMock(return_value=SimpleNamespace(id=888001))
    server_logs_ch.permissions_for = MagicMock(
        return_value=discord.Permissions(send_messages=True, embed_links=True)
    )

    general_ch = MagicMock(spec=discord.TextChannel)
    general_ch.id = 9002
    general_ch.name = "general"

    class _Role:
        def __init__(self, pos: int) -> None:
            self.position = pos
        def __ge__(self, other: "_Role") -> bool:
            return self.position >= other.position

    guild = MagicMock(spec=discord.Guild)
    guild.id = 555001
    guild.name = "Scenario Guild"
    guild.owner_id = 1
    guild.me = MagicMock(spec=discord.Member)
    guild.me.id = 999999
    guild.me.guild_permissions = discord.Permissions(view_audit_log=False)
    guild.me.top_role = _Role(50)
    guild.get_channel = MagicMock(
        side_effect=lambda cid: server_logs_ch if cid == 9001 else general_ch
    )
    bot.get_guild = MagicMock(return_value=guild)

    server_logs_ch.guild = guild
    general_ch.guild = guild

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
    member.id = 42
    member.display_name = "TestMember"
    member.name = "TestMember"
    member.nick = None
    member.bot = False
    member.roles = []
    member.timed_out_until = None
    member.premium_since = None
    member.pending = False
    member.guild_avatar = None
    member.guild = guild
    member.guild_permissions = discord.Permissions.none()
    member.top_role = _Role(1)
    member.send = AsyncMock()

    def _ix(user: discord.Member) -> MagicMock:
        ix = MagicMock(spec=discord.Interaction)
        ix.guild = guild
        ix.user = user
        ix.channel = general_ch
        ix.response = MagicMock()
        ix.response.defer = AsyncMock()
        ix.response.send_message = AsyncMock()
        ix.response.is_done = MagicMock(return_value=True)
        ix.followup = MagicMock()
        ix.followup.send = AsyncMock()
        return ix

    try:
        # Configure /modlogs channel:#server-logs (ordinary member rejected, leader succeeds)
        ix_member = _ix(member)
        await modlogs_cog.channel.callback(modlogs_cog, ix_member, server_logs_ch, "set", "all")
        ix_member.response.send_message.assert_awaited_once()
        assert (await bot.db.ensure_guild_config(guild.id)).get("mod_log_channel_id") is None

        ix_leader = _ix(leader)
        await modlogs_cog.channel.callback(modlogs_cog, ix_leader, server_logs_ch, "set", "all")
        assert (await bot.db.ensure_guild_config(guild.id)).get("mod_log_channel_id") == 9001

        # 1. Send message in #general
        msg = MagicMock(spec=discord.Message)
        msg.id = 70001
        msg.guild = guild
        msg.channel = general_ch
        msg.author = member
        msg.content = "Hello #general!"
        msg.attachments = []
        msg.embeds = []
        msg.reference = None
        msg.pinned = False
        msg.flags = SimpleNamespace(value=0)
        msg.created_at = datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)
        await audit_cog.on_message(msg)

        # 2. Edit message
        msg_after = MagicMock(spec=discord.Message)
        msg_after.id = 70001
        msg_after.guild = guild
        msg_after.channel = general_ch
        msg_after.author = member
        msg_after.content = "Edited in #general https://example.com"
        msg_after.attachments = []
        msg_after.embeds = []
        msg_after.reference = None
        msg_after.pinned = False
        msg_after.flags = SimpleNamespace(value=0)
        msg_after.created_at = msg.created_at
        msg_after.edited_at = datetime(2026, 12, 21, 9, 1, tzinfo=timezone.utc)
        await audit_cog.on_message_edit(msg, msg_after)

        # 3. Delete message (uncached in RAM -> recovered from persistent snapshot!)
        await audit_cog.on_raw_message_delete(
            SimpleNamespace(guild_id=guild.id, channel_id=general_ch.id, message_id=70001, cached_message=None)
        )
        del_rows = await bot.db.query_activity_logs(guild.id, event_type="message_delete", message_id=70001)
        assert len(del_rows) == 1
        assert "Edited in #general" in (del_rows[0]["before_state"] or "")

        # 4. Bulk delete messages
        await audit_cog.on_raw_bulk_message_delete(
            SimpleNamespace(guild_id=guild.id, channel_id=general_ch.id, message_ids={70001, 70002}, cached_messages=[])
        )

        # 5. Change member nickname
        member_nick = MagicMock(spec=discord.Member)
        member_nick.id = 42
        member_nick.name = "TestMember"
        member_nick.nick = "NewNick"
        member_nick.roles = []
        member_nick.timed_out_until = None
        member_nick.premium_since = None
        member_nick.pending = False
        member_nick.guild_avatar = None
        member_nick.guild = guild
        await audit_cog.on_member_update(member, member_nick)

        # 6. Add and remove role
        vip_role = MagicMock(spec=discord.Role)
        vip_role.id = 301
        vip_role.name = "VIP"
        member_with_role = MagicMock(spec=discord.Member)
        member_with_role.id = 42
        member_with_role.name = "TestMember"
        member_with_role.nick = "NewNick"
        member_with_role.roles = [vip_role]
        member_with_role.timed_out_until = None
        member_with_role.premium_since = None
        member_with_role.pending = False
        member_with_role.guild_avatar = None
        member_with_role.guild = guild
        await audit_cog.on_member_update(member_nick, member_with_role)
        await audit_cog.on_member_update(member_with_role, member_nick)

        # 7. Change role permissions (enable Administrator)
        r_before = SimpleNamespace(
            id=301, name="VIP", color=discord.Color.blue(), position=2,
            hoist=False, mentionable=False, display_icon=None,
            permissions=discord.Permissions(send_messages=True), guild=guild,
        )
        r_after = SimpleNamespace(
            id=301, name="VIP", color=discord.Color.blue(), position=2,
            hoist=False, mentionable=False, display_icon=None,
            permissions=discord.Permissions(send_messages=True, administrator=True), guild=guild,
        )
        await audit_cog.on_guild_role_update(r_before, r_after)

        # 8 & 9. Rename channel & change channel permission overwrites
        ch_before = MagicMock(spec=discord.TextChannel)
        ch_before.id = 9002
        ch_before.name = "general"
        ch_before.category = None
        ch_before.position = 1
        ch_before.type = discord.ChannelType.text
        ch_before.topic = None
        ch_before.slowmode_delay = 0
        ch_before.nsfw = False
        ch_before.overwrites = {}
        ch_before.guild = guild

        ch_after = MagicMock(spec=discord.TextChannel)
        ch_after.id = 9002
        ch_after.name = "general-chat"
        ch_after.category = None
        ch_after.position = 1
        ch_after.type = discord.ChannelType.text
        ch_after.topic = None
        ch_after.slowmode_delay = 0
        ch_after.nsfw = False
        ch_after.overwrites = {vip_role: discord.PermissionOverwrite(send_messages=False)}
        ch_after.guild = guild
        await audit_cog.on_guild_channel_update(ch_before, ch_after)

        # 10. Move member between voice channels
        vc1 = SimpleNamespace(id=801, name="Voice 1")
        vc2 = SimpleNamespace(id=802, name="Voice 2")
        vs1 = SimpleNamespace(channel=vc1, self_mute=False, self_deaf=False, mute=False, deaf=False, self_video=False, self_stream=False)
        vs2 = SimpleNamespace(channel=vc2, self_mute=False, self_deaf=False, mute=False, deaf=False, self_video=False, self_stream=False)
        await audit_cog.on_voice_state_update(member, vs1, vs2)

        # 11. Change server settings
        g_before = SimpleNamespace(name="Old Guild", icon=None, banner=None, verification_level=discord.VerificationLevel.low,
                                   default_notifications=discord.NotificationLevel.all_messages,
                                   explicit_content_filter=discord.ContentFilter.disabled, afk_channel=None,
                                   afk_timeout=300, system_channel=None, rules_channel=None,
                                   public_updates_channel=None, description=None, vanity_url_code=None, features=[])
        g_after = SimpleNamespace(id=guild.id, me=guild.me, get_channel=guild.get_channel, name="Scenario Guild", icon=None, banner=None,
                                  verification_level=discord.VerificationLevel.high,
                                  default_notifications=discord.NotificationLevel.all_messages,
                                  explicit_content_filter=discord.ContentFilter.disabled, afk_channel=None,
                                  afk_timeout=300, system_channel=None, rules_channel=None,
                                  public_updates_channel=None, description=None, vanity_url_code=None, features=[])
        await audit_cog.on_guild_update(g_before, g_after)

        # 12. Execute a moderation command (/warn)
        await warn_cog.warn.callback(warn_cog, _ix(leader), member, "Scenario test warning")

        # Flush delivery queue and verify embeds delivered to #server-logs
        delivered = await bot.audit_service.process_delivery_queue(max_batch=50)
        assert delivered >= 10
        assert server_logs_ch.send.await_count >= 11

        # Verify /modlogs status and /modlogs test
        await modlogs_cog.status.callback(modlogs_cog, _ix(leader))
        await modlogs_cog.test_channel.callback(modlogs_cog, _ix(leader))
    finally:
        await bot.close()


@pytest.mark.asyncio
async def test_only_message_edits_logged_and_multiple_edits_update_existing_embed(tmp_path: Path) -> None:
    cfg = BotConfig(
        discord_token="dummy",
        dev_guild_id=None,
        database_path=tmp_path / "edit_only.db",
        log_level=20,
        log_file=tmp_path / "edit_only.log",
        default_role_ids={},
    )
    bot = ModerationBot(cfg)
    await bot.db.connect()
    for ext in COGS:
        await bot.load_extension(ext)

    audit_cog = bot.get_cog("Audit Logging")
    assert audit_cog is not None

    existing_log_msg = MagicMock(spec=discord.Message)
    existing_log_msg.id = 888900
    existing_log_msg.edit = AsyncMock()

    server_logs_ch = MagicMock(spec=discord.TextChannel)
    server_logs_ch.id = 9001
    server_logs_ch.name = "server-logs"
    server_logs_ch.send = AsyncMock(return_value=existing_log_msg)
    server_logs_ch.fetch_message = AsyncMock(return_value=existing_log_msg)

    general_ch = MagicMock(spec=discord.TextChannel)
    general_ch.id = 9002
    general_ch.name = "general"

    guild = MagicMock(spec=discord.Guild)
    guild.id = 555002
    guild.name = "Edit Only Guild"
    guild.me = MagicMock(spec=discord.Member)
    guild.me.guild_permissions = discord.Permissions(view_audit_log=False)
    guild.get_channel = MagicMock(
        side_effect=lambda cid: server_logs_ch if cid == 9001 else general_ch
    )
    bot.get_guild = MagicMock(return_value=guild)

    author = MagicMock(spec=discord.Member)
    author.id = 42
    author.bot = False
    author.__str__ = lambda self: "TestAuthor"

    try:
        await bot.db.update_guild_config(guild.id, mod_log_channel_id=server_logs_ch.id)

        # 1 & 2. Send two normal messages -> NO LOG
        for mid, txt in ((1001, "hello world"), (1002, "second normal message")):
            m = MagicMock(spec=discord.Message)
            m.id = mid
            m.guild = guild
            m.channel = general_ch
            m.author = author
            m.content = txt
            m.attachments = []
            m.embeds = []
            m.reference = None
            m.created_at = datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)
            await audit_cog.on_message(m)

        await bot.audit_service.process_delivery_queue(max_batch=20)
        server_logs_ch.send.assert_not_awaited()
        assert await bot.db.query_activity_logs(guild.id, event_type="message_sent") == []

        # 3. Edit the first message -> ONE edit log
        b1 = MagicMock(spec=discord.Message)
        b1.id = 1001
        b1.guild = guild
        b1.channel = general_ch
        b1.author = author
        b1.content = "hello world"
        b1.attachments = []
        b1.embeds = []
        b1.pinned = False
        b1.flags = SimpleNamespace(value=0)

        a1 = MagicMock(spec=discord.Message)
        a1.id = 1001
        a1.guild = guild
        a1.channel = general_ch
        a1.author = author
        a1.content = "hello brave world"
        a1.attachments = []
        a1.embeds = []
        a1.reference = None
        a1.pinned = False
        a1.flags = SimpleNamespace(value=0)
        a1.created_at = datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)
        a1.edited_at = datetime(2026, 12, 21, 10, 1, tzinfo=timezone.utc)

        await audit_cog.on_message_edit(b1, a1)
        await bot.audit_service.process_delivery_queue(max_batch=20)
        assert server_logs_ch.send.await_count == 1
        existing_log_msg.edit.assert_not_awaited()

        # 4. Edit it again -> updates the EXISTING log embed via Message.edit()
        a2 = MagicMock(spec=discord.Message)
        a2.id = 1001
        a2.guild = guild
        a2.channel = general_ch
        a2.author = author
        a2.content = "hello updated universe"
        a2.attachments = []
        a2.embeds = []
        a2.reference = None
        a2.pinned = False
        a2.flags = SimpleNamespace(value=0)
        a2.created_at = a1.created_at
        a2.edited_at = datetime(2026, 12, 21, 10, 2, tzinfo=timezone.utc)

        await audit_cog.on_message_edit(a1, a2)
        await bot.audit_service.process_delivery_queue(max_batch=20)
        assert server_logs_ch.send.await_count == 1
        existing_log_msg.edit.assert_awaited_once()
        updated_embed = existing_log_msg.edit.call_args.kwargs["embed"]
        fields = {f.name: f.value for f in updated_embed.fields}
        assert fields["BEFORE"] == "hello world"
        assert fields["AFTER"] == "hello updated universe"
        assert "Text replaced" in fields["Details"]
    finally:
        await bot.close()
