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

    async def _resolve_appeal(
        self, guild: discord.Guild, query: object
    ) -> Optional[dict]:
        """Resolve an appeal by number (#12 / 12) or by member name/mention/ID."""
        raw = str(query).strip()
        cleaned = raw.lstrip("#").strip()
        if cleaned.isdigit():
            by_id = await self.bot.db.get_appeal(guild.id, int(cleaned))
            if by_id is not None:
                return by_id

        # Check mention (<@123> / <@!123>) or raw user ID
        mention_id = raw.strip("<@!>").strip()
        target_user_ids: list[int] = []
        if mention_id.isdigit():
            target_user_ids.append(int(mention_id))
        else:
            q_lower = raw.lower()
            for m in getattr(guild, "members", ()):
                names = (
                    getattr(m, "name", ""),
                    getattr(m, "display_name", ""),
                    getattr(m, "global_name", "") or "",
                )
                if any(q_lower in n.lower() for n in names if n):
                    target_user_ids.append(m.id)

        if not target_user_ids:
            return None

        pending = await self.bot.db.get_appeals(guild.id, status="pending", limit=50)
        for row in pending:
            if int(row["user_id"]) in target_user_ids:
                return row
        all_appeals = await self.bot.db.get_appeals(guild.id, limit=50)
        for row in all_appeals:
            if int(row["user_id"]) in target_user_ids:
                return row
        return None

    async def _appeal_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        if interaction.guild is None:
            return []
        pending = await self.bot.db.get_appeals(interaction.guild.id, status="pending", limit=25)
        q = current.strip().lower()
        choices: list[app_commands.Choice[str]] = []
        for row in pending:
            aid = int(row["appeal_id"])
            uid = int(row["user_id"])
            member = interaction.guild.get_member(uid)
            member_name = (
                member.display_name if member is not None else f"User {uid}"
            )
            reason_preview = str(row.get("reason") or "").replace("\n", " ")
            label = f"#{aid} — {member_name}: {reason_preview}"
            if len(label) > 100:
                label = label[:97] + "..."
            if not q or q in label.lower():
                choices.append(app_commands.Choice(name=label, value=str(aid)))
            if len(choices) >= 25:
                break
        return choices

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

        await interaction.response.defer(ephemeral=True)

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

        await interaction.followup.send(
            embed=success_embed(
                "Appeal Submitted",
                f"Your appeal **#{appeal['appeal_id']}** has been submitted for staff review.",
            ),
            ephemeral=True,
        )

    @app_commands.command(name="review", description="Approve an appeal and optionally clear the referenced case/warning.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.describe(
        appeal="Select a pending appeal, or enter an appeal number or member name",
        note="Staff review note",
    )
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.MODERATOR)
    async def review(
        self,
        interaction: discord.Interaction,
        appeal: str,
        note: Optional[str] = None,
    ) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        await interaction.response.defer()
        existing = await self._resolve_appeal(interaction.guild, appeal)
        if existing is None:
            await interaction.followup.send(
                embed=error_embed("Not Found", f"No matching appeal found for `{appeal}`."),
                ephemeral=True,
            )
            return
        appeal_id = int(existing["appeal_id"])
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

    @review.autocomplete("appeal")
    async def review_appeal_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        return await self._appeal_autocomplete(interaction, current)

    @app_commands.command(name="dismiss", description="Dismiss/deny a pending moderation appeal.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.describe(
        appeal="Select a pending appeal, or enter an appeal number or member name",
        note="Reason for dismissal",
    )
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.MODERATOR)
    async def dismiss(
        self,
        interaction: discord.Interaction,
        appeal: str,
        note: Optional[str] = None,
    ) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        await interaction.response.defer()
        existing = await self._resolve_appeal(interaction.guild, appeal)
        if existing is None:
            await interaction.followup.send(
                embed=error_embed("Not Found", f"No matching appeal found for `{appeal}`."),
                ephemeral=True,
            )
            return
        appeal_id = int(existing["appeal_id"])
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

    @dismiss.autocomplete("appeal")
    async def dismiss_appeal_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        return await self._appeal_autocomplete(interaction, current)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AppealsCog(bot))
