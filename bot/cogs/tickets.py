"""Support ticket system with interactive panel, channel management, and SQLite persistence."""

from __future__ import annotations

import logging
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from utils.checks import require_staff_level
from utils.embeds import error_embed, info_embed, success_embed
from utils.permissions import StaffLevel, get_staff_level

logger = logging.getLogger("modbot.tickets")


class TicketPanelView(discord.ui.View):
    """Persistent button view to open a support ticket."""

    def __init__(self, bot: commands.Bot) -> None:
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.button(
        label="Open Support Ticket",
        style=discord.ButtonStyle.primary,
        emoji="🎫",
        custom_id="modbot:ticket_open",
    )
    async def open_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button["TicketPanelView"]
    ) -> None:
        cog = self.bot.get_cog("Ticket System")
        if cog is not None:
            await cog._open_ticket_for_user(interaction, "General Support")


class TicketCloseView(discord.ui.View):
    """Persistent button view inside a ticket channel to close it."""

    def __init__(self, bot: commands.Bot) -> None:
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.button(
        label="Close Ticket",
        style=discord.ButtonStyle.danger,
        emoji="🔒",
        custom_id="modbot:ticket_close",
    )
    async def close_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button["TicketCloseView"]
    ) -> None:
        cog = self.bot.get_cog("Ticket System")
        if cog is not None:
            await cog._close_ticket_in_channel(interaction)


class TicketsCog(commands.Cog, name="Ticket System"):
    """Manage support tickets, panels, and member access."""

    ticket_group = app_commands.Group(
        name="ticket",
        description="Support ticket management and panel commands.",
    )

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.bot.add_view(TicketPanelView(self.bot))
        self.bot.add_view(TicketCloseView(self.bot))

    async def _open_ticket_for_user(
        self, interaction: discord.Interaction, topic: str
    ) -> None:
        assert interaction.guild is not None
        assert isinstance(interaction.user, discord.Member)
        await interaction.response.defer(ephemeral=True)

        existing = await self.bot.db.get_open_ticket_by_user(
            interaction.guild.id, interaction.user.id
        )
        if existing is not None:
            ch = interaction.guild.get_channel(int(existing["channel_id"]))
            mention = ch.mention if ch else f"`#{existing['channel_id']}`"
            await interaction.followup.send(
                embed=error_embed("Ticket Already Open", f"You already have an open ticket: {mention}."),
                ephemeral=True,
            )
            return

        t_cfg = await self.bot.db.ensure_ticket_config(interaction.guild.id)
        category = (
            interaction.guild.get_channel(int(t_cfg["category_id"]))
            if t_cfg.get("category_id")
            else None
        )
        if not isinstance(category, discord.CategoryChannel):
            category = None

        overwrites: dict[discord.Role | discord.Member, discord.PermissionOverwrite] = {
            interaction.guild.default_role: discord.PermissionOverwrite(view_channel=False),
            interaction.user: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True
            ),
        }
        if interaction.guild.me:
            overwrites[interaction.guild.me] = discord.PermissionOverwrite(
                view_channel=True, send_messages=True, manage_channels=True
            )
        if t_cfg.get("staff_role_id"):
            staff_role = interaction.guild.get_role(int(t_cfg["staff_role_id"]))
            if staff_role is not None:
                overwrites[staff_role] = discord.PermissionOverwrite(
                    view_channel=True, send_messages=True, read_message_history=True
                )

        safe_name = "".join(c for c in interaction.user.name.lower() if c.isalnum() or c == "-")[:16] or "user"
        try:
            ticket_ch = await interaction.guild.create_text_channel(
                name=f"ticket-{safe_name}",
                category=category,
                overwrites=overwrites,
                reason=f"Support ticket opened by {interaction.user}",
            )
        except discord.HTTPException as exc:
            await interaction.followup.send(
                embed=error_embed("Ticket Creation Failed", f"Could not create ticket channel: `{exc}`"),
                ephemeral=True,
            )
            return

        record = await self.bot.db.create_ticket(
            interaction.guild.id, ticket_ch.id, interaction.user.id, topic
        )
        welcome = info_embed(
            f"Ticket #{record['ticket_id']} — {topic}",
            f"Hello {interaction.user.mention}, a staff member will assist you shortly.\n"
            "Click **Close Ticket** or use `/ticket close` when resolved.",
        )
        await ticket_ch.send(embed=welcome, view=TicketCloseView(self.bot))
        await interaction.followup.send(
            embed=success_embed("Ticket Opened", f"Created your support ticket: {ticket_ch.mention}"),
            ephemeral=True,
        )

    async def _close_ticket_in_channel(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        assert interaction.channel is not None
        assert isinstance(interaction.user, discord.Member)

        ticket = await self.bot.db.get_open_ticket_by_channel(interaction.channel.id)
        if ticket is None:
            await interaction.response.send_message(
                embed=error_embed("Not a Ticket", "This channel is not an active open ticket."),
                ephemeral=True,
            )
            return

        guild_cfg = await self.bot.db.ensure_guild_config(interaction.guild.id)
        is_staff = get_staff_level(interaction.user, guild_cfg) >= StaffLevel.TRIAL_MODERATOR
        if interaction.user.id != int(ticket["user_id"]) and not is_staff:
            await interaction.response.send_message(
                embed=error_embed("Access Denied", "Only the ticket creator or staff can close this ticket."),
                ephemeral=True,
            )
            return

        await interaction.response.defer()
        await self.bot.db.close_ticket(int(ticket["ticket_id"]), interaction.user.id)

        t_cfg = await self.bot.db.ensure_ticket_config(interaction.guild.id)
        if t_cfg.get("transcript_channel_id"):
            tr_ch = interaction.guild.get_channel(int(t_cfg["transcript_channel_id"]))
            if isinstance(tr_ch, discord.TextChannel):
                await tr_ch.send(
                    embed=info_embed(
                        f"Ticket #{ticket['ticket_id']} Closed",
                        f"**Opened By:** <@{ticket['user_id']}>\n"
                        f"**Closed By:** {interaction.user.mention}\n"
                        f"**Topic:** {ticket['topic']}",
                    )
                )

        await interaction.followup.send(
            embed=success_embed("Ticket Closed", f"Ticket `#{ticket['ticket_id']}` has been closed and archived.")
        )
        if isinstance(interaction.channel, discord.TextChannel):
            try:
                await interaction.channel.delete(reason=f"Ticket #{ticket['ticket_id']} closed by {interaction.user}")
            except discord.HTTPException:
                pass

    @ticket_group.command(name="setup", description="Configure ticket category, staff role, and transcript channel.")
    @app_commands.describe(
        category="Category for new ticket channels",
        staff_role="Staff role with access to tickets",
        transcript_channel="Channel for closed ticket logs",
    )
    @require_staff_level(StaffLevel.LEADER)
    async def setup(
        self,
        interaction: discord.Interaction,
        category: Optional[discord.CategoryChannel] = None,
        staff_role: Optional[discord.Role] = None,
        transcript_channel: Optional[discord.TextChannel] = None,
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        await self.bot.db.update_ticket_config(
            interaction.guild.id,
            category_id=category.id if category else None,
            staff_role_id=staff_role.id if staff_role else None,
            transcript_channel_id=transcript_channel.id if transcript_channel else None,
        )
        await interaction.followup.send(
            embed=success_embed(
                "Ticket Settings Saved",
                f"Category: {category.mention if category else 'None'}\n"
                f"Staff Role: {staff_role.mention if staff_role else 'None'}\n"
                f"Transcripts: {transcript_channel.mention if transcript_channel else 'None'}",
            ),
            ephemeral=True,
        )

    @ticket_group.command(name="panel", description="Post an interactive ticket creation panel in a channel.")
    @app_commands.describe(channel="Target channel (defaults to current)", title="Panel title", description="Panel description")
    @require_staff_level(StaffLevel.LEADER)
    async def panel(
        self,
        interaction: discord.Interaction,
        channel: Optional[discord.TextChannel] = None,
        title: str = "Support Tickets",
        description: str = "Click the button below to open a private support ticket with our staff team.",
    ) -> None:
        assert interaction.guild is not None
        target_ch = channel or interaction.channel
        if not isinstance(target_ch, discord.TextChannel):
            await interaction.response.send_message(
                embed=error_embed("Invalid Channel", "Select a text channel."), ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)
        await target_ch.send(embed=info_embed(title, description), view=TicketPanelView(self.bot))
        await interaction.followup.send(
            embed=success_embed("Ticket Panel Posted", f"Posted ticket panel in {target_ch.mention}."),
            ephemeral=True,
        )

    @ticket_group.command(name="open", description="Open a new support ticket.")
    @app_commands.describe(topic="Reason or topic for the ticket")
    @app_commands.checks.cooldown(1, 30.0)
    async def open(self, interaction: discord.Interaction, topic: str = "General Support") -> None:
        await self._open_ticket_for_user(interaction, topic[:100])

    @ticket_group.command(name="close", description="Close the current support ticket.")
    async def close(self, interaction: discord.Interaction) -> None:
        await self._close_ticket_in_channel(interaction)

    @ticket_group.command(name="add", description="Add a member to the current ticket channel.")
    @app_commands.describe(member="Member to add")
    @require_staff_level(StaffLevel.MODERATOR)
    async def add(self, interaction: discord.Interaction, member: discord.Member) -> None:
        assert interaction.channel is not None
        await interaction.response.defer()
        ticket = await self.bot.db.get_open_ticket_by_channel(interaction.channel.id)
        if ticket is None or not isinstance(interaction.channel, discord.TextChannel):
            await interaction.followup.send(
                embed=error_embed("Not a Ticket", "Use this inside an open ticket channel."), ephemeral=True
            )
            return
        await interaction.channel.set_permissions(member, view_channel=True, send_messages=True, read_message_history=True)
        await interaction.followup.send(
            embed=success_embed("Member Added", f"Added {member.mention} to this ticket.")
        )

    @ticket_group.command(name="remove", description="Remove a member from the current ticket channel.")
    @app_commands.describe(member="Member to remove")
    @require_staff_level(StaffLevel.MODERATOR)
    async def remove(self, interaction: discord.Interaction, member: discord.Member) -> None:
        assert interaction.channel is not None
        await interaction.response.defer()
        ticket = await self.bot.db.get_open_ticket_by_channel(interaction.channel.id)
        if ticket is None or not isinstance(interaction.channel, discord.TextChannel):
            await interaction.followup.send(
                embed=error_embed("Not a Ticket", "Use this inside an open ticket channel."), ephemeral=True
            )
            return
        await interaction.channel.set_permissions(member, overwrite=None)
        await interaction.followup.send(
            embed=success_embed("Member Removed", f"Removed {member.mention} from this ticket.")
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(TicketsCog(bot))
