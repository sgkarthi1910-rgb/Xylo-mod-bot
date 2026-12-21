"""Appeal submission and staff review slash commands."""

from __future__ import annotations

from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from utils.checks import require_staff_level
from utils.converters import sanitize_reason
from utils.embeds import error_embed, info_embed, success_embed, warning_embed
from utils.permissions import StaffLevel


class AppealsCog(commands.Cog, name="Appeals & Review"):
    """Commands for submitting, reviewing, and dismissing moderation appeals."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="appeal", description="Submit an appeal for a warning or moderation case.")
    @app_commands.describe(reason="Explanation for your appeal", case_id="Optional Case ID you are appealing")
    @app_commands.checks.cooldown(1, 30.0)
    async def appeal(
        self,
        interaction: discord.Interaction,
        reason: str,
        case_id: Optional[int] = None,
    ) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                embed=error_embed("Server Only", "Appeals must be submitted inside a server."),
                ephemeral=True,
            )
            return

        clean_reason = sanitize_reason(reason)
        appeal = await self.bot.db.create_appeal(
            guild_id=interaction.guild.id,
            user_id=interaction.user.id,
            reason=clean_reason,
            case_id=case_id,
        )

        alert = info_embed(
            f"New Appeal #{appeal['appeal_id']}",
            f"**User:** {interaction.user.mention} (`{interaction.user.id}`)\n"
            + (f"**Case:** #{case_id}\n" if case_id else "")
            + f"**Reason:** {clean_reason}\n\nUse `/review` or `/dismiss` to handle this appeal.",
        )
        await self.bot.logging_service.send_alert_embed(
            interaction.guild, "security_alert_channel_id", alert
        )

        await interaction.response.send_message(
            embed=success_embed(
                "Appeal Submitted",
                f"Your appeal **#{appeal['appeal_id']}** has been submitted for staff review.",
            ),
            ephemeral=True,
        )

    @app_commands.command(name="review", description="Approve an appeal and optionally clear the referenced case/warning.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.describe(appeal_id="Appeal ID to approve", note="Staff review note")
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.MODERATOR)
    async def review(
        self,
        interaction: discord.Interaction,
        appeal_id: int,
        note: Optional[str] = None,
    ) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        await interaction.response.defer()
        existing = await self.bot.db.get_appeal(interaction.guild.id, appeal_id)
        if existing is None:
            await interaction.followup.send(
                embed=error_embed("Not Found", f"Appeal `#{appeal_id}` does not exist."),
                ephemeral=True,
            )
            return
        if existing["status"] != "pending":
            await interaction.followup.send(
                embed=warning_embed("Already Handled", f"Appeal `#{appeal_id}` is already `{existing['status']}`."),
                ephemeral=True,
            )
            return

        clean_note = sanitize_reason(note, "Approved by staff.")
        updated = await self.bot.db.update_appeal(
            interaction.guild.id, appeal_id, "approved", interaction.user.id, clean_note
        )
        if existing.get("case_id"):
            await self.bot.db.update_case_status(
                interaction.guild.id, int(existing["case_id"]), "resolved"
            )

        target_id = int(existing["user_id"])
        target = interaction.guild.get_member(target_id) or discord.Object(id=target_id)
        await self.bot.logging_service.log_action(
            guild=interaction.guild,
            moderator=interaction.user,
            target=target,
            action="appeal_approved",
            reason=f"Appeal #{appeal_id}: {clean_note}",
            status="resolved",
        )
        if isinstance(target, discord.Member):
            await self.bot.logging_service.notify_member(
                interaction.guild, target, "appeal_approved", clean_note, str(interaction.user)
            )

        await interaction.followup.send(
            embed=success_embed(
                f"Appeal #{appeal_id} Approved",
                f"Appeal by <@{target_id}> approved.\n**Note:** {updated['review_note'] if updated else clean_note}",
            )
        )

    @app_commands.command(name="dismiss", description="Dismiss/deny a pending moderation appeal.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.describe(appeal_id="Appeal ID to dismiss", note="Reason for dismissal")
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.MODERATOR)
    async def dismiss(
        self,
        interaction: discord.Interaction,
        appeal_id: int,
        note: Optional[str] = None,
    ) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        await interaction.response.defer()
        existing = await self.bot.db.get_appeal(interaction.guild.id, appeal_id)
        if existing is None:
            await interaction.followup.send(
                embed=error_embed("Not Found", f"Appeal `#{appeal_id}` does not exist."),
                ephemeral=True,
            )
            return
        if existing["status"] != "pending":
            await interaction.followup.send(
                embed=warning_embed("Already Handled", f"Appeal `#{appeal_id}` is already `{existing['status']}`."),
                ephemeral=True,
            )
            return

        clean_note = sanitize_reason(note, "Dismissed by staff.")
        await self.bot.db.update_appeal(
            interaction.guild.id, appeal_id, "dismissed", interaction.user.id, clean_note
        )
        target_id = int(existing["user_id"])
        target = interaction.guild.get_member(target_id) or discord.Object(id=target_id)
        await self.bot.logging_service.log_action(
            guild=interaction.guild,
            moderator=interaction.user,
            target=target,
            action="appeal_dismissed",
            reason=f"Appeal #{appeal_id}: {clean_note}",
            status="resolved",
        )
        await interaction.followup.send(
            embed=warning_embed(
                f"Appeal #{appeal_id} Dismissed",
                f"Appeal by <@{target_id}> dismissed.\n**Note:** {clean_note}",
            )
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AppealsCog(bot))
