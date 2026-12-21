"""Moderation information, case lookup, snipe, and server/user info commands."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

import discord
from discord import app_commands
from discord.ext import commands

from utils.checks import require_staff_level
from utils.converters import sanitize_reason
from utils.embeds import PaginationView, case_embed, error_embed, info_embed, success_embed
from utils.permissions import STAFF_ROLE_NAMES, StaffLevel, get_staff_level


class InformationCog(commands.Cog, name="Moderation Information"):
    """Commands for inspecting users, servers, cases, modlogs, avatars, and snipes."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._deleted_messages: dict[int, dict[str, Any]] = {}
        self._edited_messages: dict[int, dict[str, Any]] = {}
        self._removed_reactions: dict[int, dict[str, Any]] = {}

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent) -> None:
        if payload.guild_id is None:
            return
        self._removed_reactions[payload.channel_id] = {
            "user_id": payload.user_id,
            "message_id": payload.message_id,
            "emoji": str(payload.emoji),
            "removed_at": datetime.now(timezone.utc),
        }

    @commands.Cog.listener()
    async def on_message_delete(self, message: discord.Message) -> None:
        if message.guild is None or message.author.bot:
            return
        self._deleted_messages[message.channel.id] = {
            "author": str(message.author),
            "author_avatar": message.author.display_avatar.url,
            "content": message.content or "*[No text content / attachment only]*",
            "deleted_at": datetime.now(timezone.utc),
        }

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message) -> None:
        if before.guild is None or before.author.bot:
            return
        if before.content == after.content:
            return
        self._edited_messages[before.channel.id] = {
            "author": str(before.author),
            "author_avatar": before.author.display_avatar.url,
            "before": before.content or "*[Empty]*",
            "after": after.content or "*[Empty]*",
            "edited_at": datetime.now(timezone.utc),
        }

    @app_commands.command(name="userinfo", description="Display detailed information about a user.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.describe(user="Member or user to inspect (defaults to you)")
    @app_commands.checks.cooldown(1, 2.0)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR)
    async def userinfo(
        self, interaction: discord.Interaction, user: Optional[discord.User] = None
    ) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        await interaction.response.defer()
        target: discord.User | discord.Member = user or interaction.user
        member = interaction.guild.get_member(target.id)
        guild_config = await self.bot.db.ensure_guild_config(interaction.guild.id)

        embed = info_embed(f"User Info — {target}")
        embed.set_thumbnail(url=target.display_avatar.url)
        embed.add_field(name="User ID", value=f"`{target.id}`", inline=True)
        embed.add_field(
            name="Account Created",
            value=f"<t:{int(target.created_at.timestamp())}:R>",
            inline=True,
        )

        if member is not None:
            staff_rank = STAFF_ROLE_NAMES[get_staff_level(member, guild_config)]
            embed.add_field(name="Staff Rank", value=staff_rank, inline=True)
            if member.joined_at:
                embed.add_field(
                    name="Joined Server",
                    value=f"<t:{int(member.joined_at.timestamp())}:R>",
                    inline=True,
                )
            roles = [r.mention for r in reversed(member.roles) if not r.is_default()]
            embed.add_field(
                name=f"Roles ({len(roles)})",
                value=" ".join(roles[:15]) if roles else "None",
                inline=False,
            )

        cases = await self.bot.db.get_user_cases(interaction.guild.id, target.id, limit=100)
        warns = await self.bot.db.get_warnings(interaction.guild.id, target.id, active_only=True)
        embed.add_field(name="Moderation Cases", value=str(len(cases)), inline=True)
        embed.add_field(name="Active Warnings", value=str(len(warns)), inline=True)

        await interaction.followup.send(embed=embed)

    @app_commands.command(name="serverinfo", description="Display server statistics and moderation overview.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR)
    async def serverinfo(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        g = interaction.guild
        embed = info_embed(f"Server Info — {g.name}")
        if g.icon:
            embed.set_thumbnail(url=g.icon.url)
        embed.add_field(name="Server ID", value=f"`{g.id}`", inline=True)
        embed.add_field(name="Owner", value=f"<@{g.owner_id}>", inline=True)
        embed.add_field(name="Members", value=str(g.member_count or len(g.members)), inline=True)
        embed.add_field(name="Text Channels", value=str(len(g.text_channels)), inline=True)
        embed.add_field(name="Voice Channels", value=str(len(g.voice_channels)), inline=True)
        embed.add_field(name="Roles", value=str(len(g.roles)), inline=True)
        embed.add_field(
            name="Created",
            value=f"<t:{int(g.created_at.timestamp())}:R>",
            inline=True,
        )
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="modhistory", description="View moderation history for a member.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.describe(user="Member or user to inspect")
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR)
    async def modhistory(self, interaction: discord.Interaction, user: discord.User) -> None:
        await self.history.callback(self, interaction, user)

    @app_commands.command(name="modstats", description="View server-wide moderation and AutoMod statistics.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.cooldown(1, 5.0)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR)
    async def modstats(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        stats = await self.bot.db.get_guild_stats(interaction.guild.id)

        embed = info_embed(f"Moderation Statistics — {interaction.guild.name}")
        embed.add_field(name="Total Cases", value=str(stats["total_cases"]), inline=True)
        embed.add_field(name="Active Warnings", value=str(stats["active_warnings"]), inline=True)
        embed.add_field(
            name="AutoMod Violations",
            value=str(stats["total_automod_violations"]),
            inline=True,
        )
        embed.add_field(name="Raid Events", value=str(stats["raid_events"]), inline=True)

        if stats["by_action"]:
            breakdown = "\n".join(
                f"`{row['action']}`: **{row['cnt']}**" for row in stats["by_action"]
            )
            embed.add_field(name="Top Actions", value=breakdown, inline=False)

        await interaction.followup.send(embed=embed)

    @app_commands.command(name="case", description="Inspect a specific moderation case by Case ID.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.describe(case_id="Server case number")
    @app_commands.checks.cooldown(1, 2.0)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR)
    async def case(self, interaction: discord.Interaction, case_id: int) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        record = await self.bot.db.get_case(interaction.guild.id, case_id)
        if record is None:
            await interaction.followup.send(embed=error_embed("Case Not Found", f"Case `#{case_id}` does not exist."))
            return
        await interaction.followup.send(embed=case_embed(record))

    @app_commands.command(name="reason", description="Update the reason for an existing moderation case.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.describe(case_id="Server case number", new_reason="New reason text")
    @app_commands.checks.cooldown(1, 2.0)
    @require_staff_level(StaffLevel.MODERATOR)
    async def reason(
        self, interaction: discord.Interaction, case_id: int, new_reason: str
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        existing = await self.bot.db.get_case(interaction.guild.id, case_id)
        if existing is None:
            await interaction.followup.send(embed=error_embed("Case Not Found", f"Case `#{case_id}` does not exist."))
            return

        clean_reason = sanitize_reason(new_reason)
        updated = await self.bot.db.update_case_reason(interaction.guild.id, case_id, clean_reason)
        if updated:
            await self.bot.logging_service.update_case_log(interaction.guild, updated)

        await interaction.followup.send(
            embed=success_embed("Case Reason Updated", f"Case **#{case_id}** updated to:\n{clean_reason}")
        )

    @app_commands.command(name="history", description="View combined moderation & warning history for a user.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.describe(user="User to inspect")
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR)
    async def history(self, interaction: discord.Interaction, user: discord.User) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()

        cases = await self.bot.db.get_user_cases(interaction.guild.id, user.id, limit=100)
        if not cases:
            await interaction.followup.send(
                embed=info_embed(f"History — {user}", "This user has a clean record.")
            )
            return

        def build_page(items: list[dict[str, Any]], page: int, total: int) -> discord.Embed:
            lines = [
                f"**#{c['guild_case_number']}** `{str(c['action']).upper()}` ({c['status']}) — {c['reason'][:90]}\n"
                f"↳ By {c['moderator_name']} on `{c['created_at'][:10]}`"
                for c in items
            ]
            embed = info_embed(f"Moderation History — {user} ({len(cases)})", "\n\n".join(lines))
            embed.set_footer(text=f"Page {page}/{total}")
            return embed

        view = PaginationView(interaction.user.id, cases, page_size=5, embed_builder=build_page)
        await interaction.followup.send(embed=view.build_current_embed(), view=view)

    @app_commands.command(name="modhistory", description="View moderation history for a member.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.describe(user="Member or user to inspect")
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR)
    async def modhistory(self, interaction: discord.Interaction, user: discord.User) -> None:
        await self.history.callback(self, interaction, user)

    @app_commands.command(name="modstats", description="View server-wide moderation and AutoMod statistics.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.cooldown(1, 5.0)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR)
    async def modstats(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        stats = await self.bot.db.get_guild_stats(interaction.guild.id)

        embed = info_embed(f"Moderation Statistics — {interaction.guild.name}")
        embed.add_field(name="Total Cases", value=str(stats["total_cases"]), inline=True)
        embed.add_field(name="Active Warnings", value=str(stats["active_warnings"]), inline=True)
        embed.add_field(
            name="AutoMod Violations",
            value=str(stats["total_automod_violations"]),
            inline=True,
        )
        embed.add_field(name="Raid Events", value=str(stats["raid_events"]), inline=True)

        if stats["by_action"]:
            breakdown = "\n".join(
                f"`{row['action']}`: **{row['cnt']}**" for row in stats["by_action"]
            )
            embed.add_field(name="Top Actions", value=breakdown, inline=False)

        await interaction.followup.send(embed=embed)

    @app_commands.command(name="help", description="List all moderation, AutoMod, community, leveling, music, and config commands.")
    @app_commands.checks.cooldown(1, 3.0)
    async def help_command(self, interaction: discord.Interaction) -> None:
        embed = info_embed(
            "Xylo Moderation Bot — Help",
            "Complete list of all slash commands organized by category.",
        )
        embed.add_field(
            name="🔨 Ban & Kick",
            value="`/ban`, `/unban`, `/tempban`, `/softban`, `/massban`, `/banlist`, `/baninfo`, `/kick`, `/masskick`",
            inline=False,
        )
        embed.add_field(
            name="⏳ Timeout & Mute",
            value="`/timeout`, `/untimeout`, `/tempmute`, `/mute`, `/unmute`",
            inline=False,
        )
        embed.add_field(
            name="⚠️ Warnings, Appeals & Diagnostics",
            value=(
                "`/warn`, `/unwarn`, `/warnremove`, `/warnings`, `/clearwarns`, `/editwarn`, `/warnhistory`, "
                "`/appeal`, `/review`, `/dismiss`, `/testdm`"
            ),
            inline=False,
        )
        embed.add_field(
            name="🧹 Messages & Channels",
            value="`/purge`, `/clear`, `/slowmode`, `/lock`, `/unlock`, `/hide`, `/unhide`, `/nuke`",
            inline=False,
        )
        embed.add_field(
            name="🛡️ AutoMod & Raid Protection",
            value=(
                "`/automod enable`, `/automod disable`, `/automod status`, `/automod settings`, "
                "`/automod toggle`, `/automod sensitivity`, `/automod whitelist`, `/automod blacklist`, "
                "`/automod allow_domain`, `/automod ignore_channel`, `/automod ignore_role`, "
                "`/automod threshold`, `/automod test`, `/lockdown`, `/unlockdown`, `/raidstatus`"
            ),
            inline=False,
        )
        embed.add_field(
            name="📊 Info & Snipes",
            value=(
                "`/help`, `/userinfo`, `/serverinfo`, `/modhistory`, `/modstats`, `/case`, `/reason`, "
                "`/history`, `/avatar`, `/snipe`, `/editsnipe`, `/reactionsnipe`, `/dashboard`"
            ),
            inline=False,
        )
        embed.add_field(
            name="📜 ModLogs & Audit",
            value=(
                "`/modlogs view`, `/modlogs user`, `/modlogs channel`, `/modlogs category`, "
                "`/modlogs date`, `/modlogs search`, `/modlogs case`, `/modlogs export`, "
                "`/modlogs backup`, `/modlogs retention`, `/modlogs toggle`, `/modlogs status`, `/modlogs test`"
            ),
            inline=False,
        )
        embed.add_field(
            name="⚙️ Server Configuration",
            value=(
                "`/config view`, `/config log_channel`, `/config automod_channel`, `/config dedicated_log`, "
                "`/config mute_role`, `/config staff_role`, `/config dm_notifications`, "
                "`/config auto_safeguards`, `/config escalation`"
            ),
            inline=False,
        )
        embed.add_field(
            name="🎫 Tickets",
            value="`/ticket setup`, `/ticket panel`, `/ticket open`, `/ticket close`, `/ticket add`, `/ticket remove`",
            inline=False,
        )
        embed.add_field(
            name="🎉 Community, Welcome & Giveaways",
            value=(
                "`/welcome setup`, `/welcome leave`, `/welcome disable`, `/welcome test`, "
                "`/leave setup`, `/leave disable`, `/leave test`, "
                "`/giveaway start`, `/giveaway end`, `/giveaway reroll`, `/giveaway list`, "
                "`/reactionrole add`, `/reactionrole remove`, `/reactionrole list`, `/announce`, `/poll`"
            ),
            inline=False,
        )
        embed.add_field(
            name="📈 Leveling",
            value="`/leveling enable`, `/leveling disable`, `/leveling channel`, `/leveling setxp`, `/rank`, `/leaderboard`",
            inline=False,
        )
        embed.add_field(
            name="🎵 Music",
            value=(
                "`/music join`, `/music leave`, `/music play`, `/music pause`, `/music resume`, "
                "`/music skip`, `/music stop`, `/music queue`, `/music nowplaying`"
            ),
            inline=False,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="avatar", description="Display a user's avatar in full size.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.describe(user="User to inspect (defaults to you)")
    @app_commands.checks.cooldown(1, 2.0)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR)
    async def avatar(
        self, interaction: discord.Interaction, user: Optional[discord.User] = None
    ) -> None:
        target = user or interaction.user
        embed = info_embed(f"Avatar — {target}")
        embed.set_image(url=target.display_avatar.url)
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="snipe", description="Show the most recently deleted message in this channel.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR)
    async def snipe(self, interaction: discord.Interaction) -> None:
        if interaction.channel is None:
            return
        data = self._deleted_messages.get(interaction.channel.id)
        if not data:
            await interaction.response.send_message(
                embed=info_embed("Nothing to Snipe", "No recently deleted messages recorded in this channel."),
                ephemeral=True,
            )
            return

        embed = info_embed(f"Deleted Message — {data['author']}", data["content"])
        embed.set_thumbnail(url=data["author_avatar"])
        embed.timestamp = data["deleted_at"]
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="editsnipe", description="Show the most recently edited message in this channel.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR)
    async def editsnipe(self, interaction: discord.Interaction) -> None:
        if interaction.channel is None:
            return
        data = self._edited_messages.get(interaction.channel.id)
        if not data:
            await interaction.response.send_message(
                embed=info_embed("Nothing to Edit-Snipe", "No recently edited messages recorded in this channel."),
                ephemeral=True,
            )
            return

        embed = info_embed(f"Edited Message — {data['author']}")
        embed.add_field(name="Before", value=data["before"][:1024], inline=False)
        embed.add_field(name="After", value=data["after"][:1024], inline=False)
        embed.set_thumbnail(url=data["author_avatar"])
        embed.timestamp = data["edited_at"]
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="reactionsnipe", description="Show the most recently removed reaction in this channel.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR)
    async def reactionsnipe(self, interaction: discord.Interaction) -> None:
        if interaction.channel is None:
            return
        data = self._removed_reactions.get(interaction.channel.id)
        if not data:
            await interaction.response.send_message(
                embed=info_embed("Nothing to Reaction-Snipe", "No recently removed reactions recorded in this channel."),
                ephemeral=True,
            )
            return

        embed = info_embed(
            "Removed Reaction",
            f"**User:** <@{data['user_id']}> (`{data['user_id']}`)\n"
            f"**Emoji:** {data['emoji']}\n"
            f"**Message ID:** `{data['message_id']}`",
        )
        embed.timestamp = data["removed_at"]
        await interaction.response.send_message(embed=embed)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(InformationCog(bot))
