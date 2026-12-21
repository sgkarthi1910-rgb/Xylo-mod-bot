"""Kick management slash commands."""

from __future__ import annotations

from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from utils.checks import require_bot_permissions, require_staff_level
from utils.converters import parse_user_ids, sanitize_reason
from utils.embeds import ConfirmationView, error_embed, success_embed, warning_embed
from utils.permissions import StaffLevel, validate_moderation_target


class KickCog(commands.Cog, name="Kick Management"):
    """Commands for kicking and mass-kicking members."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="kick", description="Kick a member from the server.")
    @app_commands.default_permissions(kick_members=True)
    @app_commands.describe(member="Member to kick", reason="Reason for the kick")
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.MODERATOR, "kick_members")
    @require_bot_permissions(kick_members=True)
    async def kick(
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
            case = await self.bot.mod_service.kick_user(
                guild=interaction.guild,
                moderator=interaction.user,
                target=member,
                reason=clean_reason,
            )
        except discord.HTTPException as exc:
            await interaction.followup.send(embed=error_embed("Kick Failed", str(exc)))
            return

        await interaction.followup.send(
            embed=success_embed(
                "Member Kicked",
                f"**{member}** (`{member.id}`) has been kicked.\n"
                f"**Case:** #{case['guild_case_number']}\n**Reason:** {clean_reason}",
            )
        )

    @app_commands.command(name="masskick", description="Kick multiple members at once (requires confirmation).")
    @app_commands.default_permissions(kick_members=True)
    @app_commands.describe(
        user_ids="Space or comma-separated member IDs or mentions (max 25)",
        reason="Reason for mass kick",
    )
    @app_commands.checks.cooldown(1, 10.0)
    @require_staff_level(StaffLevel.HEAD_MODERATOR, "kick_members")
    @require_bot_permissions(kick_members=True)
    async def masskick(
        self,
        interaction: discord.Interaction,
        user_ids: str,
        reason: Optional[str] = None,
    ) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        ids = parse_user_ids(user_ids, max_ids=25)
        if not ids:
            await interaction.response.send_message(
                embed=error_embed("Invalid Input", "Provide at least one valid member ID or mention."),
                ephemeral=True,
            )
            return

        clean_reason = sanitize_reason(reason, "Mass kick executed by staff.")
        view = ConfirmationView(interaction.user.id)
        await interaction.response.send_message(
            embed=warning_embed(
                "Confirm Mass Kick",
                f"You are about to kick **{len(ids)}** member(s).\n**Reason:** {clean_reason}",
            ),
            view=view,
        )
        await view.wait()
        if view.confirmed is not True:
            if view.confirmed is None:
                await interaction.edit_original_response(
                    embed=warning_embed("Timed Out", "Mass kick confirmation timed out."),
                    view=None,
                )
            return

        guild_config = await self.bot.db.ensure_guild_config(interaction.guild.id)
        kicked_count = 0
        skipped: list[str] = []

        for uid in ids:
            member = interaction.guild.get_member(uid)
            if member is None:
                skipped.append(f"`{uid}` (not in server)")
                continue
            check = validate_moderation_target(
                interaction.user, member, interaction.guild, guild_config, interaction.guild.me
            )
            if not check.allowed:
                skipped.append(f"`{uid}` ({check.reason})")
                continue
            try:
                await self.bot.mod_service.kick_user(
                    guild=interaction.guild,
                    moderator=interaction.user,
                    target=member,
                    reason=clean_reason,
                )
                kicked_count += 1
            except discord.HTTPException as exc:
                skipped.append(f"`{uid}` ({exc})")

        summary = f"Kicked **{kicked_count}/{len(ids)}** member(s).\n**Reason:** {clean_reason}"
        if skipped:
            summary += "\n\n**Skipped:**\n" + "\n".join(skipped[:10])
        await interaction.edit_original_response(
            embed=success_embed("Mass Kick Complete", summary),
            view=None,
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(KickCog(bot))
