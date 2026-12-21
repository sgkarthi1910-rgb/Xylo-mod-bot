"""Automated tests for Tickets, Announcements, Welcome/Leave, Polls, Giveaways,
Reaction Roles, Leveling, Music, and /reactionsnipe.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bot"))

from config import BotConfig
from main import COGS, ModerationBot


def _ix(guild: MagicMock, user: MagicMock, channel: MagicMock) -> MagicMock:
    ix = MagicMock(spec=discord.Interaction)
    ix.guild = guild
    ix.guild_id = guild.id
    ix.user = user
    ix.channel = channel
    ix.response = MagicMock()
    ix.response.defer = AsyncMock()
    ix.response.send_message = AsyncMock()
    ix.response.edit_message = AsyncMock()
    ix.response.is_done = MagicMock(return_value=True)
    ix.followup = MagicMock()
    ix.followup.send = AsyncMock(return_value=SimpleNamespace(id=555001))
    return ix


@pytest.mark.asyncio
async def test_all_new_community_ticket_leveling_music_and_reactionsnipe(tmp_path: Path) -> None:
    cfg = BotConfig(
        discord_token="dummy",
        dev_guild_id=None,
        database_path=tmp_path / "new_features.db",
        log_level=20,
        log_file=tmp_path / "new_features.log",
        default_role_ids={},
    )
    bot = ModerationBot(cfg)
    await bot.db.connect()
    for ext in COGS:
        await bot.load_extension(ext)
    bot._connection.user = SimpleNamespace(id=999999, name="ModBot")

    text_ch = MagicMock(spec=discord.TextChannel)
    text_ch.id = 3001
    text_ch.name = "general"
    text_ch.mention = "<#3001>"
    text_ch.send = AsyncMock(return_value=SimpleNamespace(id=444001))
    text_ch.set_permissions = AsyncMock()
    text_ch.delete = AsyncMock()

    ticket_ch = MagicMock(spec=discord.TextChannel)
    ticket_ch.id = 3002
    ticket_ch.name = "ticket-member"
    ticket_ch.mention = "<#3002>"
    ticket_ch.send = AsyncMock(return_value=SimpleNamespace(id=444002))
    ticket_ch.set_permissions = AsyncMock()
    ticket_ch.delete = AsyncMock()

    role = MagicMock(spec=discord.Role)
    role.id = 201
    role.name = "Community"
    role.mention = "<@&201>"

    guild = MagicMock(spec=discord.Guild)
    guild.id = 888001
    guild.name = "Feature Guild"
    guild.owner_id = 1
    guild.member_count = 10
    guild.default_role = role
    guild.voice_client = None
    guild.get_channel = MagicMock(side_effect=lambda cid: ticket_ch if cid == 3002 else text_ch)
    guild.get_role = MagicMock(return_value=role)
    guild.create_text_channel = AsyncMock(return_value=ticket_ch)

    leader = MagicMock(spec=discord.Member)
    leader.id = 1
    leader.name = "Leader"
    leader.display_name = "Leader"
    leader.mention = "<@1>"
    leader.bot = False
    leader.roles = []
    leader.guild = guild
    leader.guild_permissions = discord.Permissions.all()
    leader.display_avatar = SimpleNamespace(url="https://example.com/1.png")
    leader.voice = None

    member = MagicMock(spec=discord.Member)
    member.id = 50
    member.name = "Member"
    member.display_name = "Member"
    member.mention = "<@50>"
    member.bot = False
    member.roles = []
    member.guild = guild
    member.guild_permissions = discord.Permissions.none()
    member.display_avatar = SimpleNamespace(url="https://example.com/50.png")
    member.add_roles = AsyncMock()
    member.remove_roles = AsyncMock()

    voice_ch = MagicMock(spec=discord.VoiceChannel)
    voice_ch.name = "Music Room"
    voice_client = MagicMock(spec=discord.VoiceClient)
    voice_client.is_connected = MagicMock(return_value=True)
    voice_client.is_playing = MagicMock(return_value=False)
    voice_client.is_paused = MagicMock(return_value=False)
    voice_client.disconnect = AsyncMock()
    voice_ch.connect = AsyncMock(return_value=voice_client)
    leader.voice = SimpleNamespace(channel=voice_ch)

    guild.me = leader
    guild.get_member = MagicMock(side_effect=lambda uid: leader if uid == 1 else member)
    bot.get_guild = MagicMock(return_value=guild)

    try:
        # 1. Tickets
        t_cog = bot.get_cog("Ticket System")
        await t_cog.setup.callback(t_cog, _ix(guild, leader, text_ch), None, role, text_ch)
        await t_cog.panel.callback(t_cog, _ix(guild, leader, text_ch), text_ch)
        await t_cog.open.callback(t_cog, _ix(guild, member, text_ch), "Need help")
        assert await bot.db.get_open_ticket_by_user(guild.id, member.id) is not None
        await t_cog.add.callback(t_cog, _ix(guild, leader, ticket_ch), leader)
        await t_cog.remove.callback(t_cog, _ix(guild, leader, ticket_ch), leader)
        await t_cog.close.callback(t_cog, _ix(guild, member, ticket_ch))
        assert await bot.db.get_open_ticket_by_user(guild.id, member.id) is None

        # 2. Announcements
        c_cog = bot.get_cog("Community & Engagement")
        await c_cog.announce.callback(c_cog, _ix(guild, leader, text_ch), text_ch, "Big News", "Details", role, None)
        text_ch.send.assert_awaited()

        # 3. Welcome & Leave
        await c_cog.welcome_setup.callback(
            c_cog,
            _ix(guild, leader, text_ch),
            text_ch,
            "Member: {member_count} | ID: {user_id} | Joined: {joined_at}",
        )
        await c_cog.welcome_leave.callback(c_cog, _ix(guild, leader, text_ch), text_ch)
        await c_cog.on_member_join(member)
        sent_embed = text_ch.send.call_args_list[-1].kwargs["embed"]
        assert "{member_count}" not in sent_embed.description
        assert "{user_id}" not in sent_embed.description
        assert "{joined_at}" not in sent_embed.description
        assert "Member: 10" in sent_embed.description
        assert "ID: 50" in sent_embed.description
        await c_cog.on_member_remove(member)
        await c_cog.welcome_test.callback(c_cog, _ix(guild, leader, text_ch))
        await c_cog.welcome_disable.callback(c_cog, _ix(guild, leader, text_ch), "both")
        await c_cog.leave_setup.callback(c_cog, _ix(guild, leader, text_ch), text_ch, "Bye {username}!")
        await c_cog.leave_test.callback(c_cog, _ix(guild, leader, text_ch))
        await c_cog.leave_disable.callback(c_cog, _ix(guild, leader, text_ch))

        # 4. Polls
        await c_cog.poll.callback(c_cog, _ix(guild, leader, text_ch), "Best color?", "Blue", "Red")
        voted = await bot.db.record_poll_vote(1, member.id, 0)
        assert voted is not None

        # 5. Giveaways
        await c_cog.giveaway_start.callback(c_cog, _ix(guild, leader, text_ch), "1h", "Nitro", 1)
        added, cnt = await bot.db.add_giveaway_entrant(1, member.id)
        assert added and cnt == 1
        await c_cog.giveaway_list.callback(c_cog, _ix(guild, leader, text_ch))
        await c_cog.giveaway_end.callback(c_cog, _ix(guild, leader, text_ch), 1)
        await c_cog.giveaway_reroll.callback(c_cog, _ix(guild, leader, text_ch), 1)

        # 6. Reaction Roles
        await c_cog.rr_add.callback(c_cog, _ix(guild, leader, text_ch), "12345", "⭐", role)
        await c_cog.rr_list.callback(c_cog, _ix(guild, leader, text_ch))
        await c_cog.on_raw_reaction_add(
            SimpleNamespace(guild_id=guild.id, message_id=12345, user_id=member.id, emoji="⭐", member=member)
        )
        member.add_roles.assert_awaited_once()
        await c_cog.on_raw_reaction_remove(
            SimpleNamespace(guild_id=guild.id, message_id=12345, user_id=member.id, emoji="⭐")
        )
        member.remove_roles.assert_awaited_once()
        await c_cog.rr_remove.callback(c_cog, _ix(guild, leader, text_ch), "12345", "⭐")

        # 7. Leveling
        l_cog = bot.get_cog("Leveling System")
        await l_cog.enable.callback(l_cog, _ix(guild, leader, text_ch))
        await l_cog.channel.callback(l_cog, _ix(guild, leader, text_ch), text_ch)
        await l_cog.on_message(SimpleNamespace(guild=guild, author=member, channel=text_ch))
        await l_cog.setxp.callback(l_cog, _ix(guild, leader, text_ch), member, 400)
        await l_cog.rank.callback(l_cog, _ix(guild, member, text_ch), member)
        await l_cog.leaderboard.callback(l_cog, _ix(guild, member, text_ch))
        await l_cog.disable.callback(l_cog, _ix(guild, leader, text_ch))

        # 8. Music
        m_cog = bot.get_cog("Music System")
        await m_cog.join.callback(m_cog, _ix(guild, leader, text_ch))
        guild.voice_client = voice_client
        await m_cog.play.callback(m_cog, _ix(guild, leader, text_ch), "https://example.com/song.mp3")
        voice_client.is_playing = MagicMock(return_value=True)
        await m_cog.pause.callback(m_cog, _ix(guild, leader, text_ch))
        voice_client.is_playing = MagicMock(return_value=False)
        voice_client.is_paused = MagicMock(return_value=True)
        await m_cog.resume.callback(m_cog, _ix(guild, leader, text_ch))
        voice_client.is_paused = MagicMock(return_value=False)
        await m_cog.queue.callback(m_cog, _ix(guild, leader, text_ch))
        await m_cog.nowplaying.callback(m_cog, _ix(guild, leader, text_ch))
        await m_cog.skip.callback(m_cog, _ix(guild, leader, text_ch))
        await m_cog.stop.callback(m_cog, _ix(guild, leader, text_ch))
        await m_cog.leave.callback(m_cog, _ix(guild, leader, text_ch))

        # 9. /reactionsnipe
        info_cog = bot.get_cog("Moderation Information")
        await info_cog.on_raw_reaction_remove(
            SimpleNamespace(guild_id=guild.id, channel_id=text_ch.id, message_id=999, user_id=member.id, emoji="🔥")
        )
        ix_rs = _ix(guild, leader, text_ch)
        await info_cog.reactionsnipe.callback(info_cog, ix_rs)
        ix_rs.response.send_message.assert_awaited()
    finally:
        await bot.close()
