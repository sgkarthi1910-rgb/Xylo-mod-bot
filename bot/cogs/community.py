"""Community features: Announcements, Welcome/Leave messages, Polls, Giveaways, and Reaction Roles."""

from __future__ import annotations

import json
import logging
import random
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils.checks import require_staff_level
from utils.converters import parse_duration
from utils.embeds import error_embed, info_embed, success_embed
from utils.permissions import StaffLevel

logger = logging.getLogger("modbot.community")


class PollVoteView(discord.ui.View):
    """Interactive voting buttons for /poll."""

    def __init__(self, bot: commands.Bot, poll_id: int, options: list[str]) -> None:
        super().__init__(timeout=None)
        self.bot = bot
        self.poll_id = poll_id
        for idx, label in enumerate(options[:5]):
            btn = discord.ui.Button(
                label=f"{idx + 1}. {label[:60]}",
                style=discord.ButtonStyle.secondary,
                custom_id=f"modbot:poll:{poll_id}:{idx}",
            )
            btn.callback = self._make_callback(idx)
            self.add_item(btn)

    def _make_callback(self, idx: int):
        async def _cb(interaction: discord.Interaction) -> None:
            row = await self.bot.db.record_poll_vote(self.poll_id, interaction.user.id, idx)
            if row is None:
                await interaction.response.send_message("Poll not found.", ephemeral=True)
                return
            options = json.loads(row["options"])
            votes: dict[str, int] = json.loads(row["votes"])
            counts = [sum(1 for v in votes.values() if v == i) for i in range(len(options))]
            total = len(votes)
            lines = [
                f"**{i + 1}. {opt}** — `{counts[i]}` vote(s) ({(counts[i] / total * 100) if total else 0:.0f}%)"
                for i, opt in enumerate(options)
            ]
            embed = info_embed(f"📊 {row['question']}", "\n".join(lines))
            embed.set_footer(text=f"Poll #{self.poll_id} | Total votes: {total}")
            await interaction.response.edit_message(embed=embed, view=self)

        return _cb


class GiveawayJoinView(discord.ui.View):
    """Interactive entry button for /giveaway."""

    def __init__(self, bot: commands.Bot, giveaway_id: int) -> None:
        super().__init__(timeout=None)
        self.bot = bot
        self.giveaway_id = giveaway_id
        btn = discord.ui.Button(
            label="Enter Giveaway",
            style=discord.ButtonStyle.success,
            emoji="🎉",
            custom_id=f"modbot:gw:{giveaway_id}",
        )
        btn.callback = self._on_join
        self.add_item(btn)

    async def _on_join(self, interaction: discord.Interaction) -> None:
        added, count = await self.bot.db.add_giveaway_entrant(
            self.giveaway_id, interaction.user.id
        )
        if added:
            await interaction.response.send_message(
                f"🎉 You entered the giveaway! Total entrants: **{count}**.", ephemeral=True
            )
        else:
            await interaction.response.send_message(
                f"You are already entered (or the giveaway has ended). Entrants: **{count}**.",
                ephemeral=True,
            )


class CommunityCog(commands.Cog, name="Community & Engagement"):
    """Announcements, Welcome/Leave greetings, Polls, Giveaways, and Reaction Roles."""

    welcome_group = app_commands.Group(
        name="welcome",
        description="Configure welcome greeting messages.",
        default_permissions=discord.Permissions(manage_guild=True),
    )
    leave_group = app_commands.Group(
        name="leave",
        description="Configure leave greeting messages.",
        default_permissions=discord.Permissions(manage_guild=True),
    )
    giveaway_group = app_commands.Group(
        name="giveaway",
        description="Create and manage server giveaways.",
        default_permissions=discord.Permissions(manage_guild=True),
    )
    reactionrole_group = app_commands.Group(
        name="reactionrole",
        description="Bind emoji reactions to roles on a message.",
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.giveaway_loop.start()

    async def cog_unload(self) -> None:
        self.giveaway_loop.cancel()

    @tasks.loop(seconds=30)
    async def giveaway_loop(self) -> None:
        try:
            due = await self.bot.db.get_due_giveaways(datetime.now(timezone.utc).isoformat())
            for gw in due:
                await self._conclude_giveaway(gw)
        except Exception as exc:
            logger.debug("Giveaway loop error: %s", exc)

    @giveaway_loop.before_loop
    async def before_giveaway_loop(self) -> None:
        await self.bot.wait_until_ready()

    async def _conclude_giveaway(self, gw: dict) -> list[int]:
        entrants: list[int] = json.loads(gw.get("entrants") or "[]")
        count = min(int(gw.get("winner_count", 1)), len(entrants))
        winners = random.sample(entrants, count) if count > 0 else []
        await self.bot.db.finish_giveaway(int(gw["giveaway_id"]), winners)

        guild = self.bot.get_guild(int(gw["guild_id"]))
        if guild is not None:
            ch = guild.get_channel(int(gw["channel_id"]))
            if isinstance(ch, discord.TextChannel):
                win_str = ", ".join(f"<@{w}>" for w in winners) if winners else "No valid entrants"
                try:
                    await ch.send(
                        embed=success_embed(
                            f"🎉 Giveaway Ended: {gw['prize']}",
                            f"**Winner(s):** {win_str}\n**Giveaway ID:** `#{gw['giveaway_id']}`",
                        )
                    )
                except discord.HTTPException:
                    pass
        return winners

    # ------------------------------------------------------------------
    # Announcements
    # ------------------------------------------------------------------

    @app_commands.command(name="announce", description="Send a formatted server announcement embed.")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.describe(
        channel="Target announcement channel",
        title="Announcement headline",
        message="Announcement body",
        ping_role="Optional role to mention",
        image_url="Optional image URL",
    )
    @require_staff_level(StaffLevel.HEAD_MODERATOR)
    async def announce(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        title: str,
        message: str,
        ping_role: Optional[discord.Role] = None,
        image_url: Optional[str] = None,
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        embed = info_embed(title, message)
        embed.set_footer(text=f"Announcement by {interaction.user}")
        if image_url:
            embed.set_image(url=image_url)
        content = ping_role.mention if ping_role else None
        try:
            await channel.send(content=content, embed=embed)
            await interaction.followup.send(
                embed=success_embed("Announcement Sent", f"Published announcement in {channel.mention}."),
                ephemeral=True,
            )
        except discord.HTTPException as exc:
            await interaction.followup.send(
                embed=error_embed("Announcement Failed", f"Could not send to {channel.mention}: `{exc}`"),
                ephemeral=True,
            )

    # ------------------------------------------------------------------
    # Welcome & Leave Messages
    # ------------------------------------------------------------------

    @staticmethod
    def _format_greeting(template: str, member: discord.Member) -> str:
        joined_ts = (
            f"<t:{int(member.joined_at.timestamp())}:F>"
            if getattr(member, "joined_at", None)
            else "Just now"
        )
        created_ts = (
            f"<t:{int(member.created_at.timestamp())}:R>"
            if getattr(member, "created_at", None)
            else "Unknown"
        )
        replacements = {
            "{user}": member.mention,
            "{mention}": member.mention,
            "{username}": member.display_name,
            "{name}": member.display_name,
            "{user_id}": str(member.id),
            "{id}": str(member.id),
            "{server}": member.guild.name,
            "{guild}": member.guild.name,
            "{server_id}": str(member.guild.id),
            "{count}": str(member.guild.member_count or 0),
            "{member_count}": str(member.guild.member_count or 0),
            "{joined_at}": joined_ts,
            "{created_at}": created_ts,
        }
        result = template
        for key, val in replacements.items():
            result = result.replace(key, val)
        return result

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        cfg = await self.bot.db.ensure_welcome_config(member.guild.id)
        if not cfg.get("welcome_enabled") or not cfg.get("welcome_channel_id"):
            return
        ch = member.guild.get_channel(int(cfg["welcome_channel_id"]))
        if isinstance(ch, discord.TextChannel):
            text = self._format_greeting(cfg["welcome_message"], member)
            try:
                await ch.send(embed=success_embed(f"Welcome to {member.guild.name}!", text))
            except discord.HTTPException:
                pass

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        cfg = await self.bot.db.ensure_welcome_config(member.guild.id)
        if not cfg.get("leave_enabled") or not cfg.get("leave_channel_id"):
            return
        ch = member.guild.get_channel(int(cfg["leave_channel_id"]))
        if isinstance(ch, discord.TextChannel):
            text = self._format_greeting(cfg["leave_message"], member)
            try:
                await ch.send(embed=info_embed("Member Left", text))
            except discord.HTTPException:
                pass

    @welcome_group.command(name="setup", description="Enable and configure welcome messages.")
    @app_commands.describe(channel="Welcome channel", message="Template ({user}, {server}, {count})")
    @require_staff_level(StaffLevel.LEADER)
    async def welcome_setup(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        message: str = "Welcome to **{server}**, {user}! You are member #{count}.",
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        await self.bot.db.update_welcome_config(
            interaction.guild.id,
            welcome_enabled=1,
            welcome_channel_id=channel.id,
            welcome_message=message,
        )
        await interaction.followup.send(
            embed=success_embed("Welcome Configured", f"Welcome messages enabled in {channel.mention}."),
            ephemeral=True,
        )

    @welcome_group.command(name="leave", description="Enable and configure leave messages.")
    @app_commands.describe(channel="Leave channel", message="Template ({user}, {username}, {server})")
    @require_staff_level(StaffLevel.LEADER)
    async def welcome_leave(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        message: str = "**{username}** has left **{server}**.",
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        await self.bot.db.update_welcome_config(
            interaction.guild.id,
            leave_enabled=1,
            leave_channel_id=channel.id,
            leave_message=message,
        )
        await interaction.followup.send(
            embed=success_embed("Leave Messages Configured", f"Leave messages enabled in {channel.mention}."),
            ephemeral=True,
        )

    @welcome_group.command(name="disable", description="Disable welcome or leave messages.")
    @app_commands.describe(target="Which greeting to disable")
    @require_staff_level(StaffLevel.LEADER)
    async def welcome_disable(
        self, interaction: discord.Interaction, target: Literal["welcome", "leave", "both"] = "both"
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        fields = {}
        if target in ("welcome", "both"):
            fields["welcome_enabled"] = 0
        if target in ("leave", "both"):
            fields["leave_enabled"] = 0
        await self.bot.db.update_welcome_config(interaction.guild.id, **fields)
        await interaction.followup.send(
            embed=success_embed("Greetings Disabled", f"Disabled **{target}** greeting messages."),
            ephemeral=True,
        )

    @welcome_group.command(name="test", description="Preview the configured welcome message.")
    @require_staff_level(StaffLevel.LEADER)
    async def welcome_test(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        await interaction.response.defer(ephemeral=True)
        cfg = await self.bot.db.ensure_welcome_config(interaction.guild.id)
        text = self._format_greeting(cfg["welcome_message"], interaction.user)
        await interaction.followup.send(
            embed=success_embed(f"Welcome Preview — {interaction.guild.name}", text),
            ephemeral=True,
        )

    @leave_group.command(name="setup", description="Enable and configure leave messages.")
    @app_commands.describe(channel="Leave channel", message="Template ({user}, {username}, {server}, {member_count}, {user_id})")
    @require_staff_level(StaffLevel.LEADER)
    async def leave_setup(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        message: str = "**{username}** has left **{server}**.",
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        await self.bot.db.update_welcome_config(
            interaction.guild.id,
            leave_enabled=1,
            leave_channel_id=channel.id,
            leave_message=message,
        )
        await interaction.followup.send(
            embed=success_embed("Leave Messages Configured", f"Leave messages enabled in {channel.mention}."),
            ephemeral=True,
        )

    @leave_group.command(name="disable", description="Disable leave messages.")
    @require_staff_level(StaffLevel.LEADER)
    async def leave_disable(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        await self.bot.db.update_welcome_config(interaction.guild.id, leave_enabled=0)
        await interaction.followup.send(
            embed=success_embed("Leave Messages Disabled", "Leave greeting messages are now **DISABLED**."),
            ephemeral=True,
        )

    @leave_group.command(name="test", description="Preview the configured leave message.")
    @require_staff_level(StaffLevel.LEADER)
    async def leave_test(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        await interaction.response.defer(ephemeral=True)
        cfg = await self.bot.db.ensure_welcome_config(interaction.guild.id)
        text = self._format_greeting(cfg["leave_message"], interaction.user)
        await interaction.followup.send(
            embed=info_embed(f"Leave Preview — {interaction.guild.name}", text),
            ephemeral=True,
        )

    # ------------------------------------------------------------------
    # Polls
    # ------------------------------------------------------------------

    @app_commands.command(name="poll", description="Create an interactive poll with up to 5 options.")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.describe(
        question="Poll question",
        option1="Option 1",
        option2="Option 2",
        option3="Optional Option 3",
        option4="Optional Option 4",
        option5="Optional Option 5",
    )
    @require_staff_level(StaffLevel.MODERATOR)
    async def poll(
        self,
        interaction: discord.Interaction,
        question: str,
        option1: str,
        option2: str,
        option3: Optional[str] = None,
        option4: Optional[str] = None,
        option5: Optional[str] = None,
    ) -> None:
        assert interaction.guild is not None and interaction.channel is not None
        options = [o.strip() for o in (option1, option2, option3, option4, option5) if o and o.strip()]
        await interaction.response.defer()
        poll_row = await self.bot.db.create_poll(
            interaction.guild.id, interaction.channel.id, interaction.user.id, question, options
        )
        lines = [f"**{i + 1}. {opt}** — `0` vote(s) (0%)" for i, opt in enumerate(options)]
        embed = info_embed(f"📊 {question}", "\n".join(lines))
        embed.set_footer(text=f"Poll #{poll_row['poll_id']} | Total votes: 0")
        msg = await interaction.followup.send(
            embed=embed, view=PollVoteView(self.bot, int(poll_row["poll_id"]), options)
        )
        if msg is not None and hasattr(msg, "id"):
            await self.bot.db.set_poll_message(int(poll_row["poll_id"]), msg.id)

    # ------------------------------------------------------------------
    # Giveaways
    # ------------------------------------------------------------------

    @giveaway_group.command(name="start", description="Start a new giveaway.")
    @app_commands.describe(duration="Duration (e.g. 10m, 2h, 1d)", prize="Prize name", winners="Number of winners")
    @require_staff_level(StaffLevel.MODERATOR)
    async def giveaway_start(
        self,
        interaction: discord.Interaction,
        duration: str,
        prize: str,
        winners: app_commands.Range[int, 1, 20] = 1,
    ) -> None:
        assert interaction.guild is not None and interaction.channel is not None
        secs = parse_duration(duration)
        if secs is None or secs < 10:
            await interaction.response.send_message(
                embed=error_embed("Invalid Duration", "Use a valid duration like `30m`, `2h`, `1d` (minimum 10s)."),
                ephemeral=True,
            )
            return

        ends_dt = datetime.now(timezone.utc) + timedelta(seconds=secs)
        await interaction.response.defer()
        gw = await self.bot.db.create_giveaway(
            interaction.guild.id, interaction.channel.id, interaction.user.id, prize, int(winners), ends_dt.isoformat()
        )
        embed = success_embed(
            f"🎉 Giveaway: {prize}",
            f"**Host:** {interaction.user.mention}\n"
            f"**Winners:** {winners}\n"
            f"**Ends:** <t:{int(ends_dt.timestamp())}:R>\n"
            f"Click **Enter Giveaway** below to participate!",
        )
        embed.set_footer(text=f"Giveaway #{gw['giveaway_id']}")
        msg = await interaction.followup.send(
            embed=embed, view=GiveawayJoinView(self.bot, int(gw["giveaway_id"]))
        )
        if msg is not None and hasattr(msg, "id"):
            await self.bot.db.set_giveaway_message(int(gw["giveaway_id"]), msg.id)

    @giveaway_group.command(name="end", description="End an active giveaway immediately and pick winners.")
    @app_commands.describe(giveaway_id="Giveaway ID")
    @require_staff_level(StaffLevel.MODERATOR)
    async def giveaway_end(self, interaction: discord.Interaction, giveaway_id: int) -> None:
        gw = await self.bot.db.get_giveaway(giveaway_id)
        if gw is None or gw["ended"]:
            await interaction.response.send_message(
                embed=error_embed("Giveaway Unavailable", f"Active giveaway `#{giveaway_id}` not found."),
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True)
        winners = await self._conclude_giveaway(gw)
        win_str = ", ".join(f"<@{w}>" for w in winners) if winners else "No entrants"
        await interaction.followup.send(
            embed=success_embed("Giveaway Ended", f"Giveaway `#{giveaway_id}` concluded. Winners: {win_str}"),
            ephemeral=True,
        )

    @giveaway_group.command(name="reroll", description="Reroll winner(s) for an ended giveaway.")
    @app_commands.describe(giveaway_id="Giveaway ID")
    @require_staff_level(StaffLevel.MODERATOR)
    async def giveaway_reroll(self, interaction: discord.Interaction, giveaway_id: int) -> None:
        await interaction.response.defer()
        gw = await self.bot.db.get_giveaway(giveaway_id)
        if gw is None:
            await interaction.followup.send(
                embed=error_embed("Not Found", f"Giveaway `#{giveaway_id}` not found."), ephemeral=True
            )
            return
        entrants: list[int] = json.loads(gw.get("entrants") or "[]")
        if not entrants:
            await interaction.followup.send(
                embed=error_embed("No Entrants", "There are no entrants to reroll."), ephemeral=True
            )
            return
        winners = random.sample(entrants, min(int(gw["winner_count"]), len(entrants)))
        await self.bot.db.finish_giveaway(giveaway_id, winners)
        await interaction.followup.send(
            embed=success_embed(
                f"🎉 Giveaway #{giveaway_id} Rerolled",
                f"New winner(s): {', '.join(f'<@{w}>' for w in winners)}",
            )
        )

    @giveaway_group.command(name="list", description="List active giveaways in this server.")
    @require_staff_level(StaffLevel.MODERATOR)
    async def giveaway_list(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        rows = await self.bot.db.list_active_giveaways(interaction.guild.id)
        if not rows:
            await interaction.followup.send(
                embed=info_embed("Active Giveaways", "No active giveaways."), ephemeral=True
            )
            return
        lines = [
            f"`#{r['giveaway_id']}` **{r['prize']}** — {r['winner_count']} winner(s), ends `{r['ends_at'][:19]}`"
            for r in rows
        ]
        await interaction.followup.send(embed=info_embed("Active Giveaways", "\n".join(lines)))

    # ------------------------------------------------------------------
    # Reaction Roles
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        if payload.guild_id is None:
            return
        guild = self.bot.get_guild(payload.guild_id)
        if guild is None or (self.bot.user and payload.user_id == self.bot.user.id):
            return
        rr = await self.bot.db.get_reaction_role(guild.id, payload.message_id, str(payload.emoji))
        if rr is None:
            return
        member = payload.member or guild.get_member(payload.user_id)
        role = guild.get_role(int(rr["role_id"]))
        if member and not member.bot and role:
            try:
                await member.add_roles(role, reason="Reaction Role")
            except discord.HTTPException:
                pass

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent) -> None:
        if payload.guild_id is None:
            return
        guild = self.bot.get_guild(payload.guild_id)
        if guild is None or (self.bot.user and payload.user_id == self.bot.user.id):
            return
        rr = await self.bot.db.get_reaction_role(guild.id, payload.message_id, str(payload.emoji))
        if rr is None:
            return
        member = guild.get_member(payload.user_id)
        role = guild.get_role(int(rr["role_id"]))
        if member and not member.bot and role:
            try:
                await member.remove_roles(role, reason="Reaction Role removed")
            except discord.HTTPException:
                pass

    @reactionrole_group.command(name="add", description="Bind an emoji reaction on a message to a role.")
    @app_commands.describe(message_id="Target message ID", emoji="Emoji (unicode or custom)", role="Role to assign")
    @require_staff_level(StaffLevel.LEADER)
    async def rr_add(
        self, interaction: discord.Interaction, message_id: str, emoji: str, role: discord.Role
    ) -> None:
        assert interaction.guild is not None and interaction.channel is not None
        if not message_id.strip().isdigit():
            await interaction.response.send_message(
                embed=error_embed("Invalid Message ID", "Provide a numeric message ID."), ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)
        mid = int(message_id.strip())
        await self.bot.db.add_reaction_role(
            interaction.guild.id, mid, interaction.channel.id, emoji.strip(), role.id
        )
        await interaction.followup.send(
            embed=success_embed(
                "Reaction Role Added",
                f"Reacting with {emoji.strip()} on message `{mid}` will grant {role.mention}.",
            ),
            ephemeral=True,
        )

    @reactionrole_group.command(name="remove", description="Remove a reaction role binding.")
    @app_commands.describe(message_id="Target message ID", emoji="Emoji to unbind")
    @require_staff_level(StaffLevel.LEADER)
    async def rr_remove(self, interaction: discord.Interaction, message_id: str, emoji: str) -> None:
        assert interaction.guild is not None
        if not message_id.strip().isdigit():
            await interaction.response.send_message(
                embed=error_embed("Invalid Message ID", "Provide a numeric message ID."), ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)
        await self.bot.db.remove_reaction_role(interaction.guild.id, int(message_id.strip()), emoji.strip())
        await interaction.followup.send(
            embed=success_embed("Reaction Role Removed", f"Removed {emoji.strip()} binding from `{message_id}`."),
            ephemeral=True,
        )

    @reactionrole_group.command(name="list", description="List all reaction role bindings in this server.")
    @require_staff_level(StaffLevel.MODERATOR)
    async def rr_list(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        rows = await self.bot.db.list_reaction_roles(interaction.guild.id)
        if not rows:
            await interaction.followup.send(
                embed=info_embed("Reaction Roles", "No reaction roles configured."), ephemeral=True
            )
            return
        lines = [
            f"Msg `{r['message_id']}` | {r['emoji']} → <@&{r['role_id']}>"
            for r in rows[:25]
        ]
        await interaction.followup.send(embed=info_embed("Reaction Roles", "\n".join(lines)))


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(CommunityCog(bot))
