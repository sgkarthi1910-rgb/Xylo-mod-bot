"""Timeout and mute management slash commands."""

from __future__ import annotations

from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from utils.checks import require_bot_permissions, require_staff_level
from utils.converters import MAX_TIMEOUT_SECONDS, format_duration, parse_duration, sanitize_reason
from utils.embeds import error_embed, success_embed
from utils.permissions import StaffLevel, validate_moderation_target


class TimeoutCog(commands.Cog, name="Timeout & Mute Management"):
    """Commands for timeouts and role/timeout-based mutes."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="timeout", description="Timeout a member for a specified duration (up to 28d).")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.describe(
        member="Member to timeout",
        duration="Duration (e.g. 10m, 2h, 7d)",
        reason="Reason for the timeout",
    )
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR, "moderate_members")
    @require_bot_permissions(moderate_members=True)
    async def timeout(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        duration: str,
        reason: Optional[str] = None,
    ) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        await interaction.response.defer()

        try:
            seconds = parse_duration(duration, max_seconds=MAX_TIMEOUT_SECONDS)
        except ValueError as exc:
            await interaction.followup.send(embed=error_embed("Invalid Duration", str(exc)))
            return

        guild_config = await self.bot.db.ensure_guild_config(interaction.guild.id)
        check = validate_moderation_target(
            interaction.user, member, interaction.guild, guild_config, interaction.guild.me
        )
        if not check.allowed:
            await interaction.followup.send(embed=error_embed("Permission Denied", check.reason or ""))
            return

        clean_reason = sanitize_reason(reason)
        try:
            case = await self.bot.mod_service.timeout_member(
                guild=interaction.guild,
                moderator=interaction.user,
                target=member,
                duration_seconds=seconds,
                reason=clean_reason,
            )
        except discord.HTTPException as exc:
            await interaction.followup.send(embed=error_embed("Timeout Failed", str(exc)))
            return

        await interaction.followup.send(
            embed=success_embed(
                "Member Timed Out",
                f"**{member}** timed out for **{format_duration(seconds)}**.\n"
                f"**Case:** #{case['guild_case_number']}\n**Reason:** {clean_reason}",
            )
        )

    @app_commands.command(name="untimeout", description="Remove an active timeout from a member.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.describe(member="Member to untimeout", reason="Reason for removing timeout")
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR, "moderate_members")
    @require_bot_permissions(moderate_members=True)
    async def untimeout(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        reason: Optional[str] = None,
    ) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        await interaction.response.defer()

        guild_config = await self.bot.db.ensure_guild_config(interaction.guild.id)
        check = validate_moderation_target(
            interaction.user, member, interaction.guild, guild_config, interaction.guild.me
        )
        if not check.allowed:
            await interaction.followup.send(embed=error_embed("Permission Denied", check.reason or ""))
            return

        clean_reason = sanitize_reason(reason)
        try:
            case = await self.bot.mod_service.untimeout_member(
                guild=interaction.guild,
                moderator=interaction.user,
                target=member,
                reason=clean_reason,
            )
        except discord.HTTPException as exc:
            await interaction.followup.send(embed=error_embed("Untimeout Failed", str(exc)))
            return

        await interaction.followup.send(
            embed=success_embed(
                "Timeout Removed",
                f"Removed timeout for **{member}**.\n"
                f"**Case:** #{case['guild_case_number']}\n**Reason:** {clean_reason}",
            )
        )

    @app_commands.command(name="tempmute", description="Temporarily mute a member.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.describe(
        member="Member to mute",
        duration="Duration (e.g. 15m, 1h, 3d)",
        reason="Reason for the temporary mute",
    )
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.MODERATOR, "moderate_members")
    @require_bot_permissions(moderate_members=True)
    async def tempmute(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        duration: str,
        reason: Optional[str] = None,
    ) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        await interaction.response.defer()

        try:
            seconds = parse_duration(duration, max_seconds=MAX_TIMEOUT_SECONDS)
        except ValueError as exc:
            await interaction.followup.send(embed=error_embed("Invalid Duration", str(exc)))
            return

        guild_config = await self.bot.db.ensure_guild_config(interaction.guild.id)
        check = validate_moderation_target(
            interaction.user, member, interaction.guild, guild_config, interaction.guild.me
        )
        if not check.allowed:
            await interaction.followup.send(embed=error_embed("Permission Denied", check.reason or ""))
            return

        clean_reason = sanitize_reason(reason)
        try:
            case = await self.bot.mod_service.mute_member(
                guild=interaction.guild,
                moderator=interaction.user,
                target=member,
                reason=clean_reason,
                duration_seconds=seconds,
            )
        except discord.HTTPException as exc:
            await interaction.followup.send(embed=error_embed("Tempmute Failed", str(exc)))
            return

        await interaction.followup.send(
            embed=success_embed(
                "Member Temporarily Muted",
                f"**{member}** muted for **{format_duration(seconds)}**.\n"
                f"**Case:** #{case['guild_case_number']}\n**Reason:** {clean_reason}",
            )
        )

    @app_commands.command(name="mute", description="Mute a member (uses Mute Role if configured, else 28d timeout).")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.describe(member="Member to mute", reason="Reason for the mute")
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.MODERATOR, "moderate_members")
    @require_bot_permissions(moderate_members=True)
    async def mute(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        reason: Optional[str] = None,
    ) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        await interaction.response.defer()

        guild_config = await self.bot.db.ensure_guild_config(interaction.guild.id)
        check = validate_moderation_target(
            interaction.user, member, interaction.guild, guild_config, interaction.guild.me
        )
        if not check.allowed:
            await interaction.followup.send(embed=error_embed("Permission Denied", check.reason or ""))
            return

        clean_reason = sanitize_reason(reason)
        try:
            case = await self.bot.mod_service.mute_member(
                guild=interaction.guild,
                moderator=interaction.user,
                target=member,
                reason=clean_reason,
                duration_seconds=None,
            )
        except discord.HTTPException as exc:
            await interaction.followup.send(embed=error_embed("Mute Failed", str(exc)))
            return

        await interaction.followup.send(
            embed=success_embed(
                "Member Muted",
                f"**{member}** has been muted.\n"
                f"**Case:** #{case['guild_case_number']}\n**Reason:** {clean_reason}",
            )
        )

    @app_commands.command(name="unmute", description="Unmute a member.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.describe(member="Member to unmute", reason="Reason for unmuting")
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.MODERATOR, "moderate_members")
    @require_bot_permissions(moderate_members=True)
    async def unmute(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        reason: Optional[str] = None,
    ) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        await interaction.response.defer()

        guild_config = await self.bot.db.ensure_guild_config(interaction.guild.id)
        check = validate_moderation_target(
            interaction.user, member, interaction.guild, guild_config, interaction.guild.me
        )
        if not check.allowed:
            await interaction.followup.send(embed=error_embed("Permission Denied", check.reason or ""))
            return

        clean_reason = sanitize_reason(reason)
        try:
            case = await self.bot.mod_service.untimeout_member(
                guild=interaction.guild,
                moderator=interaction.user,
                target=member,
                reason=clean_reason,
                action_name="unmute",
            )
        except discord.HTTPException as exc:
            await interaction.followup.send(embed=error_embed("Unmute Failed", str(exc)))
            return

        await interaction.followup.send(
            embed=success_embed(
                "Member Unmuted",
                f"**{member}** has been unmuted.\n"
                f"**Case:** #{case['guild_case_number']}\n**Reason:** {clean_reason}",
            )
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(TimeoutCog(bot))
