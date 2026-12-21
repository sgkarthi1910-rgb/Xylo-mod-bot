"""Message and channel management slash commands."""

from __future__ import annotations

from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from utils.checks import require_bot_permissions, require_staff_level
from utils.converters import format_duration, parse_duration, sanitize_reason
from utils.embeds import ConfirmationView, error_embed, success_embed, warning_embed
from utils.permissions import StaffLevel


class PurgeCog(commands.Cog, name="Message & Channel Management"):
    """Commands for purging messages, slowmode, locking, hiding, and nuking channels."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def _bulk_delete(
        self,
        interaction: discord.Interaction,
        amount: int,
        user: Optional[discord.User] = None,
        reason: Optional[str] = None,
        action_name: str = "purge",
    ) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        channel = interaction.channel
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            await interaction.response.send_message(
                embed=error_embed("Unsupported Channel", "This command only works in text channels or threads."),
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        check_fn = (lambda m: m.author.id == user.id) if user else (lambda m: True)

        try:
            deleted = await channel.purge(limit=amount, check=check_fn, bulk=True)
        except discord.HTTPException as exc:
            await interaction.followup.send(embed=error_embed("Purge Failed", str(exc)), ephemeral=True)
            return

        clean_reason = sanitize_reason(
            reason,
            f"Deleted {len(deleted)} message(s)" + (f" from {user}" if user else ""),
        )
        target = user or interaction.user
        case = await self.bot.logging_service.log_action(
            guild=interaction.guild,
            moderator=interaction.user,
            target=target,
            action=action_name,
            reason=clean_reason,
            channel=channel,
            status="executed",
        )
        await interaction.followup.send(
            embed=success_embed(
                "Messages Cleared",
                f"Deleted **{len(deleted)}** message(s) in {channel.mention}.\n"
                f"**Case:** #{case['guild_case_number']}",
            ),
            ephemeral=True,
        )

    @app_commands.command(name="purge", description="Bulk-delete up to 100 recent messages in this channel.")
    @app_commands.default_permissions(manage_messages=True)
    @app_commands.describe(amount="Number of messages to scan/delete (1-100)", user="Optional user filter", reason="Reason for purge")
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR, "manage_messages")
    @require_bot_permissions(manage_messages=True, read_message_history=True)
    async def purge(
        self,
        interaction: discord.Interaction,
        amount: app_commands.Range[int, 1, 100],
        user: Optional[discord.User] = None,
        reason: Optional[str] = None,
    ) -> None:
        await self._bulk_delete(interaction, amount, user=user, reason=reason, action_name="purge")

    @app_commands.command(name="clear", description="Clear recent messages in this channel (optionally by user).")
    @app_commands.default_permissions(manage_messages=True)
    @app_commands.describe(amount="Number of messages to clear (1-100)", user="Optional user filter", reason="Reason for clearing")
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR, "manage_messages")
    @require_bot_permissions(manage_messages=True, read_message_history=True)
    async def clear(
        self,
        interaction: discord.Interaction,
        amount: app_commands.Range[int, 1, 100],
        user: Optional[discord.User] = None,
        reason: Optional[str] = None,
    ) -> None:
        await self._bulk_delete(interaction, amount, user=user, reason=reason, action_name="clear")

    @app_commands.command(name="slowmode", description="Set or disable slowmode in the current channel.")
    @app_commands.default_permissions(manage_channels=True)
    @app_commands.describe(duration="Slowmode delay (e.g. 0s, 5s, 1m, 6h; 0s disables)", reason="Reason for slowmode")
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.MODERATOR, "manage_channels")
    @require_bot_permissions(manage_channels=True)
    async def slowmode(
        self,
        interaction: discord.Interaction,
        duration: str,
        reason: Optional[str] = None,
    ) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        channel = interaction.channel
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            await interaction.response.send_message(
                embed=error_embed("Unsupported Channel", "Slowmode can only be set on text channels or threads."),
                ephemeral=True,
            )
            return

        if duration.strip().lower() in {"0", "0s", "off", "disable"}:
            seconds = 0
        else:
            try:
                seconds = parse_duration(duration, max_seconds=21600)
            except ValueError as exc:
                await interaction.response.send_message(embed=error_embed("Invalid Duration", str(exc)), ephemeral=True)
                return

        await interaction.response.defer()
        clean_reason = sanitize_reason(reason)
        try:
            await channel.edit(slowmode_delay=seconds, reason=clean_reason)
        except discord.HTTPException as exc:
            await interaction.followup.send(embed=error_embed("Slowmode Failed", str(exc)))
            return

        case = await self.bot.logging_service.log_action(
            guild=interaction.guild,
            moderator=interaction.user,
            target=interaction.user,
            action="slowmode",
            reason=clean_reason,
            duration_seconds=seconds,
            channel=channel,
            status="executed",
        )
        status_text = "disabled" if seconds == 0 else f"set to **{format_duration(seconds)}**"
        await interaction.followup.send(
            embed=success_embed(
                "Slowmode Updated",
                f"Slowmode in {channel.mention} {status_text}.\n**Case:** #{case['guild_case_number']}",
            )
        )

    async def _set_channel_permission(
        self,
        interaction: discord.Interaction,
        channel: Optional[discord.TextChannel],
        reason: Optional[str],
        action: str,
        send_messages: Optional[bool] = None,
        view_channel: Optional[bool] = None,
    ) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        target_channel = channel or interaction.channel
        if not isinstance(target_channel, discord.TextChannel):
            await interaction.response.send_message(
                embed=error_embed("Unsupported Channel", "Specify or run inside a text channel."),
                ephemeral=True,
            )
            return

        await interaction.response.defer()
        clean_reason = sanitize_reason(reason)
        overwrite = target_channel.overwrites_for(interaction.guild.default_role)
        if send_messages is not None:
            overwrite.send_messages = send_messages
        if view_channel is not None:
            overwrite.view_channel = view_channel

        try:
            await target_channel.set_permissions(
                interaction.guild.default_role, overwrite=overwrite, reason=clean_reason
            )
        except discord.HTTPException as exc:
            await interaction.followup.send(embed=error_embed("Channel Update Failed", str(exc)))
            return

        case = await self.bot.logging_service.log_action(
            guild=interaction.guild,
            moderator=interaction.user,
            target=interaction.user,
            action=action,
            reason=clean_reason,
            channel=target_channel,
            status="executed",
        )
        await interaction.followup.send(
            embed=success_embed(
                f"Channel {action.title()}ed",
                f"{target_channel.mention} has been **{action}ed**.\n"
                f"**Case:** #{case['guild_case_number']}\n**Reason:** {clean_reason}",
            )
        )

    @app_commands.command(name="lock", description="Lock a text channel so @everyone cannot send messages.")
    @app_commands.default_permissions(manage_channels=True)
    @app_commands.describe(channel="Channel to lock (defaults to current)", reason="Reason for locking")
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.MODERATOR, "manage_channels")
    @require_bot_permissions(manage_channels=True)
    async def lock(
        self,
        interaction: discord.Interaction,
        channel: Optional[discord.TextChannel] = None,
        reason: Optional[str] = None,
    ) -> None:
        await self._set_channel_permission(interaction, channel, reason, "lock", send_messages=False)

    @app_commands.command(name="unlock", description="Unlock a text channel so @everyone can send messages again.")
    @app_commands.default_permissions(manage_channels=True)
    @app_commands.describe(channel="Channel to unlock (defaults to current)", reason="Reason for unlocking")
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.MODERATOR, "manage_channels")
    @require_bot_permissions(manage_channels=True)
    async def unlock(
        self,
        interaction: discord.Interaction,
        channel: Optional[discord.TextChannel] = None,
        reason: Optional[str] = None,
    ) -> None:
        await self._set_channel_permission(interaction, channel, reason, "unlock", send_messages=None)

    @app_commands.command(name="hide", description="Hide a text channel from @everyone.")
    @app_commands.default_permissions(manage_channels=True)
    @app_commands.describe(channel="Channel to hide (defaults to current)", reason="Reason for hiding")
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.SENIOR_MODERATOR, "manage_channels")
    @require_bot_permissions(manage_channels=True)
    async def hide(
        self,
        interaction: discord.Interaction,
        channel: Optional[discord.TextChannel] = None,
        reason: Optional[str] = None,
    ) -> None:
        await self._set_channel_permission(interaction, channel, reason, "hide", view_channel=False)

    @app_commands.command(name="unhide", description="Make a hidden text channel visible to @everyone.")
    @app_commands.default_permissions(manage_channels=True)
    @app_commands.describe(channel="Channel to unhide (defaults to current)", reason="Reason for unhiding")
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.SENIOR_MODERATOR, "manage_channels")
    @require_bot_permissions(manage_channels=True)
    async def unhide(
        self,
        interaction: discord.Interaction,
        channel: Optional[discord.TextChannel] = None,
        reason: Optional[str] = None,
    ) -> None:
        await self._set_channel_permission(interaction, channel, reason, "unhide", view_channel=None)

    @app_commands.command(name="nuke", description="Clone and delete a text channel to wipe all messages (requires confirmation).")
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(channel="Channel to nuke (defaults to current)", reason="Reason for nuking")
    @app_commands.checks.cooldown(1, 15.0)
    @require_staff_level(StaffLevel.HEAD_MODERATOR, "manage_channels")
    @require_bot_permissions(manage_channels=True)
    async def nuke(
        self,
        interaction: discord.Interaction,
        channel: Optional[discord.TextChannel] = None,
        reason: Optional[str] = None,
    ) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        target_channel = channel or interaction.channel
        if not isinstance(target_channel, discord.TextChannel):
            await interaction.response.send_message(
                embed=error_embed("Unsupported Channel", "Only text channels can be nuked."),
                ephemeral=True,
            )
            return

        clean_reason = sanitize_reason(reason, "Channel nuked by staff.")
        view = ConfirmationView(interaction.user.id)
        await interaction.response.send_message(
            embed=warning_embed(
                "Confirm Channel Nuke",
                f"This will permanently delete {target_channel.mention} and recreate it with identical settings.\n"
                f"**Reason:** {clean_reason}",
            ),
            view=view,
        )
        await view.wait()
        if view.confirmed is not True:
            if view.confirmed is None:
                await interaction.edit_original_response(
                    embed=warning_embed("Timed Out", "Channel nuke confirmation timed out."),
                    view=None,
                )
            return

        try:
            position = target_channel.position
            new_channel = await target_channel.clone(reason=clean_reason)
            await new_channel.edit(position=position)
            await target_channel.delete(reason=clean_reason)
        except discord.HTTPException as exc:
            await interaction.followup.send(embed=error_embed("Nuke Failed", str(exc)), ephemeral=True)
            return

        case = await self.bot.logging_service.log_action(
            guild=interaction.guild,
            moderator=interaction.user,
            target=interaction.user,
            action="nuke",
            reason=clean_reason,
            channel=new_channel,
            status="executed",
        )
        await new_channel.send(
            embed=success_embed(
                "Channel Nuked",
                f"This channel was nuked by {interaction.user.mention}.\n**Case:** #{case['guild_case_number']}\n**Reason:** {clean_reason}",
            )
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(PurgeCog(bot))
