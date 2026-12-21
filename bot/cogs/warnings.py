"""Warning management slash commands."""

from __future__ import annotations

from typing import Any, Optional

import discord
from discord import app_commands
from discord.ext import commands

from services.logging_service import send_moderation_dm
from utils.checks import require_staff_level
from utils.converters import sanitize_reason
from utils.embeds import (
    ConfirmationView,
    PaginationView,
    error_embed,
    info_embed,
    success_embed,
    warning_embed,
)
from utils.permissions import StaffLevel, validate_moderation_target


class WarningsCog(commands.Cog, name="Warning Management"):
    """Commands for issuing, editing, viewing, and clearing warnings."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="warn", description="Issue a warning to a member.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.describe(member="Member to warn", reason="Reason for the warning")
    @app_commands.checks.cooldown(1, 2.0)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR)
    async def warn(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        reason: str,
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
        print(
            f"[DM DEBUG] Moderation triggered | event=manual_warn | "
            f"guild_id={interaction.guild.id} | moderator_id={interaction.user.id}"
        )
        print(
            f"[DM DEBUG] Member identified | user_id={member.id} | "
            f"member={member} | type={type(member).__name__}"
        )
        existing_active = await self.bot.db.get_warnings(interaction.guild.id, member.id, active_only=True)
        total_warnings = len(existing_active) + 1
        print(
            f"[DM DEBUG] Warning calculated | user_id={member.id} | "
            f"total_warnings={total_warnings}"
        )
        case = await self.bot.logging_service.log_action(
            guild=interaction.guild,
            moderator=interaction.user,
            target=member,
            action="warn",
            reason=clean_reason,
            notify_target=True,
            warnings_applied=total_warnings,
        )
        warn = await self.bot.db.add_warning(
            guild_id=interaction.guild.id,
            user_id=member.id,
            moderator_id=interaction.user.id,
            moderator_name=str(interaction.user),
            reason=clean_reason,
            case_id=int(case["guild_case_number"]),
        )
        active = await self.bot.db.get_warnings(interaction.guild.id, member.id, active_only=True)
        await interaction.followup.send(
            embed=success_embed(
                "Member Warned",
                f"**{member}** received warning **#{warn['warn_id']}** (Total active: **{len(active)}**).\n"
                f"**Case:** #{case['guild_case_number']}\n**Reason:** {clean_reason}",
            )
        )

    @app_commands.command(name="unwarn", description="Revoke an active warning by its Warning ID.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.describe(warn_id="ID of the warning to revoke", reason="Reason for revoking")
    @app_commands.checks.cooldown(1, 2.0)
    @require_staff_level(StaffLevel.MODERATOR)
    async def unwarn(
        self,
        interaction: discord.Interaction,
        warn_id: int,
        reason: Optional[str] = None,
    ) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        await interaction.response.defer()

        existing = await self.bot.db.get_warning(interaction.guild.id, warn_id)
        if existing is None:
            await interaction.followup.send(embed=error_embed("Not Found", f"Warning `#{warn_id}` does not exist."))
            return
        if not existing["active"]:
            await interaction.followup.send(embed=warning_embed("Already Revoked", f"Warning `#{warn_id}` is already inactive."))
            return

        await self.bot.db.deactivate_warning(interaction.guild.id, warn_id)
        clean_reason = sanitize_reason(reason, f"Revoked warning #{warn_id}.")
        target = interaction.guild.get_member(int(existing["user_id"])) or discord.Object(id=int(existing["user_id"]))
        case = await self.bot.logging_service.log_action(
            guild=interaction.guild,
            moderator=interaction.user,
            target=target,
            action="unwarn",
            reason=clean_reason,
            status="resolved",
        )
        await interaction.followup.send(
            embed=success_embed(
                "Warning Revoked",
                f"Warning **#{warn_id}** has been revoked.\n**Case:** #{case['guild_case_number']}",
            )
        )

    @app_commands.command(name="warnremove", description="Remove/revoke an active warning by its Warning ID.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.describe(warn_id="ID of the warning to remove", reason="Reason for removing")
    @app_commands.checks.cooldown(1, 2.0)
    @require_staff_level(StaffLevel.MODERATOR)
    async def warnremove(
        self,
        interaction: discord.Interaction,
        warn_id: int,
        reason: Optional[str] = None,
    ) -> None:
        await self.unwarn.callback(self, interaction, warn_id, reason)

    @app_commands.command(name="warnings", description="View active warnings for a member.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.describe(member="Member or user to inspect")
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR)
    async def warnings(self, interaction: discord.Interaction, member: discord.User) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()

        rows = await self.bot.db.get_warnings(interaction.guild.id, member.id, active_only=True)
        if not rows:
            await interaction.followup.send(
                embed=info_embed("Active Warnings", f"**{member}** has no active warnings.")
            )
            return

        def build_page(items: list[dict[str, Any]], page: int, total: int) -> discord.Embed:
            lines = [
                f"**#{w['warn_id']}** (Case #{w['case_id'] or '?'}) — {w['reason']}\n"
                f"↳ By {w['moderator_name']} on `{w['created_at'][:10]}`"
                for w in items
            ]
            embed = info_embed(f"Active Warnings — {member} ({len(rows)})", "\n\n".join(lines))
            embed.set_footer(text=f"Page {page}/{total}")
            return embed

        view = PaginationView(interaction.user.id, rows, page_size=5, embed_builder=build_page)
        await interaction.followup.send(embed=view.build_current_embed(), view=view)

    @app_commands.command(name="clearwarns", description="Clear all active warnings for a member (requires confirmation).")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.describe(member="Member or user whose warnings to clear", reason="Reason for clearing warnings")
    @app_commands.checks.cooldown(1, 5.0)
    @require_staff_level(StaffLevel.SENIOR_MODERATOR)
    async def clearwarns(
        self,
        interaction: discord.Interaction,
        member: discord.User,
        reason: Optional[str] = None,
    ) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        active = await self.bot.db.get_warnings(interaction.guild.id, member.id, active_only=True)
        if not active:
            await interaction.response.send_message(
                embed=info_embed("No Active Warnings", f"**{member}** has no active warnings to clear."),
                ephemeral=True,
            )
            return

        clean_reason = sanitize_reason(reason, "Warnings cleared by staff.")
        view = ConfirmationView(interaction.user.id)
        await interaction.response.send_message(
            embed=warning_embed(
                "Confirm Clear Warnings",
                f"Clear **{len(active)}** active warning(s) for **{member}**?\n**Reason:** {clean_reason}",
            ),
            view=view,
        )
        await view.wait()
        if view.confirmed is not True:
            if view.confirmed is None:
                await interaction.edit_original_response(
                    embed=warning_embed("Timed Out", "Clear warnings confirmation timed out."),
                    view=None,
                )
            return

        cleared = await self.bot.db.clear_warnings(interaction.guild.id, member.id)
        case = await self.bot.logging_service.log_action(
            guild=interaction.guild,
            moderator=interaction.user,
            target=member,
            action="clearwarns",
            reason=f"{clean_reason} ({cleared} cleared)",
            status="resolved",
        )
        await interaction.edit_original_response(
            embed=success_embed(
                "Warnings Cleared",
                f"Cleared **{cleared}** active warning(s) for **{member}**.\n**Case:** #{case['guild_case_number']}",
            ),
            view=None,
        )

    @app_commands.command(name="editwarn", description="Edit the reason of an existing warning.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.describe(warn_id="Warning ID to edit", new_reason="Updated reason text")
    @app_commands.checks.cooldown(1, 2.0)
    @require_staff_level(StaffLevel.MODERATOR)
    async def editwarn(
        self,
        interaction: discord.Interaction,
        warn_id: int,
        new_reason: str,
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()

        existing = await self.bot.db.get_warning(interaction.guild.id, warn_id)
        if existing is None:
            await interaction.followup.send(embed=error_embed("Not Found", f"Warning `#{warn_id}` does not exist."))
            return

        clean_reason = sanitize_reason(new_reason)
        await self.bot.db.edit_warning(interaction.guild.id, warn_id, clean_reason)
        if existing.get("case_id"):
            updated_case = await self.bot.db.update_case_reason(
                interaction.guild.id, int(existing["case_id"]), clean_reason
            )
            if updated_case:
                await self.bot.logging_service.update_case_log(interaction.guild, updated_case)

        await interaction.followup.send(
            embed=success_embed("Warning Updated", f"Warning **#{warn_id}** reason updated to:\n{clean_reason}")
        )

    @app_commands.command(name="warnhistory", description="View all warnings (active & revoked) for a member.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.describe(member="Member or user to inspect")
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR)
    async def warnhistory(self, interaction: discord.Interaction, member: discord.User) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()

        rows = await self.bot.db.get_warnings(interaction.guild.id, member.id, active_only=False)
        if not rows:
            await interaction.followup.send(
                embed=info_embed("Warning History", f"**{member}** has no warning history.")
            )
            return

        def build_page(items: list[dict[str, Any]], page: int, total: int) -> discord.Embed:
            lines = []
            for w in items:
                state = "Active" if w["active"] else "Revoked"
                lines.append(
                    f"**#{w['warn_id']}** [{state}] — {w['reason']}\n"
                    f"↳ By {w['moderator_name']} on `{w['created_at'][:10]}`"
                )
            embed = info_embed(f"Warning History — {member} ({len(rows)} total)", "\n\n".join(lines))
            embed.set_footer(text=f"Page {page}/{total}")
            return embed

        view = PaginationView(interaction.user.id, rows, page_size=5, embed_builder=build_page)
        await interaction.followup.send(embed=view.build_current_embed(), view=view)

    @app_commands.command(
        name="testdm",
        description="Owner-only diagnostic command to test DM delivery to a member.",
    )
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(member="Member to send a diagnostic test DM to")
    async def testdm(self, interaction: discord.Interaction, member: discord.Member) -> None:
        if not await self.bot.is_owner(interaction.user):
            await interaction.response.send_message(
                embed=error_embed(
                    "Access Denied",
                    "This diagnostic command is restricted to the bot owner.",
                ),
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        guild_name = interaction.guild.name if interaction.guild else "Direct Message"
        print(
            f"[DM DEBUG] Moderation triggered | event=testdm | "
            f"guild_id={interaction.guild.id if interaction.guild else None} | "
            f"invoker_id={interaction.user.id}"
        )
        print(
            f"[DM DEBUG] Member identified | user_id={member.id} | "
            f"member={member} | type={type(member).__name__}"
        )

        test_embed = info_embed(
            "DM Diagnostic Test",
            f"This is a diagnostic test DM from **{guild_name}**.\n"
            "No moderation warning or penalty was issued.",
        )
        result = await send_moderation_dm(member, test_embed)

        if result["success"]:
            self.bot.logger.info(
                "/testdm succeeded for user %s (%s), message_id=%s",
                member,
                member.id,
                result["message_id"],
            )
            await interaction.followup.send(
                embed=success_embed(
                    "Test DM Delivered",
                    f"Discord accepted the test DM for **{member}** (`{member.id}`).\n"
                    f"**Message ID:** `{result['message_id']}`",
                ),
                ephemeral=True,
            )
        else:
            self.bot.logger.warning(
                "/testdm failed for user %s (%s): %s",
                member,
                member.id,
                result["error"],
            )
            await interaction.followup.send(
                embed=error_embed(
                    "Test DM Failed",
                    f"Could not deliver test DM to **{member}** (`{member.id}`).\n"
                    f"**Failure Reason:** `{result['error']}`",
                ),
                ephemeral=True,
            )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(WarningsCog(bot))
