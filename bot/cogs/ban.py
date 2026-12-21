"""Ban management slash commands."""

from __future__ import annotations

from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from utils.checks import require_bot_permissions, require_staff_level
from utils.converters import format_duration, parse_duration, parse_user_ids, sanitize_reason
from utils.embeds import (
    ConfirmationView,
    PaginationView,
    error_embed,
    info_embed,
    success_embed,
    warning_embed,
)
from utils.permissions import StaffLevel, validate_moderation_target


class BanCog(commands.Cog, name="Ban Management"):
    """Commands for banning, unbanning, tempbanning, softbanning, and inspecting bans."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="ban", description="Permanently ban a member or user from the server.")
    @app_commands.default_permissions(ban_members=True)
    @app_commands.describe(
        user="Member or user ID to ban",
        reason="Reason for the ban",
        delete_days="Days of message history to delete (0-7)",
    )
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.SENIOR_MODERATOR, "ban_members")
    @require_bot_permissions(ban_members=True)
    async def ban(
        self,
        interaction: discord.Interaction,
        user: discord.User,
        reason: Optional[str] = None,
        delete_days: app_commands.Range[int, 0, 7] = 0,
    ) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        await interaction.response.defer()

        guild_config = await self.bot.db.ensure_guild_config(interaction.guild.id)
        target = interaction.guild.get_member(user.id) or user
        check = validate_moderation_target(
            interaction.user, target, interaction.guild, guild_config, interaction.guild.me
        )
        if not check.allowed:
            await interaction.followup.send(embed=error_embed("Permission Denied", check.reason or ""))
            return

        clean_reason = sanitize_reason(reason)
        try:
            case = await self.bot.mod_service.ban_user(
                guild=interaction.guild,
                moderator=interaction.user,
                target=target,
                reason=clean_reason,
                delete_seconds=delete_days * 86400,
            )
        except discord.HTTPException as exc:
            await interaction.followup.send(embed=error_embed("Ban Failed", str(exc)))
            return

        await interaction.followup.send(
            embed=success_embed(
                "User Banned",
                f"**{user}** (`{user.id}`) has been banned.\n"
                f"**Case:** #{case['guild_case_number']}\n**Reason:** {clean_reason}",
            )
        )

    @app_commands.command(name="unban", description="Unban a user by their Discord ID.")
    @app_commands.default_permissions(ban_members=True)
    @app_commands.describe(user_id="Discord user ID to unban", reason="Reason for unbanning")
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.SENIOR_MODERATOR, "ban_members")
    @require_bot_permissions(ban_members=True)
    async def unban(
        self,
        interaction: discord.Interaction,
        user_id: str,
        reason: Optional[str] = None,
    ) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        await interaction.response.defer()

        ids = parse_user_ids(user_id, max_ids=1)
        if not ids:
            await interaction.followup.send(embed=error_embed("Invalid User ID", "Provide a valid numeric Discord user ID."))
            return

        clean_reason = sanitize_reason(reason)
        try:
            case = await self.bot.mod_service.unban_user(
                guild=interaction.guild,
                moderator=interaction.user,
                user_id=ids[0],
                reason=clean_reason,
            )
        except ValueError as exc:
            await interaction.followup.send(embed=error_embed("Not Banned", str(exc)))
            return
        except discord.HTTPException as exc:
            await interaction.followup.send(embed=error_embed("Unban Failed", str(exc)))
            return

        await interaction.followup.send(
            embed=success_embed(
                "User Unbanned",
                f"User ID `{ids[0]}` has been unbanned.\n"
                f"**Case:** #{case['guild_case_number']}\n**Reason:** {clean_reason}",
            )
        )

    @app_commands.command(name="tempban", description="Temporarily ban a user for a specified duration.")
    @app_commands.default_permissions(ban_members=True)
    @app_commands.describe(
        user="Member or user to temporarily ban",
        duration="Duration (e.g. 1h, 7d, 2w)",
        reason="Reason for temporary ban",
        delete_days="Days of message history to delete (0-7)",
    )
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.SENIOR_MODERATOR, "ban_members")
    @require_bot_permissions(ban_members=True)
    async def tempban(
        self,
        interaction: discord.Interaction,
        user: discord.User,
        duration: str,
        reason: Optional[str] = None,
        delete_days: app_commands.Range[int, 0, 7] = 0,
    ) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        await interaction.response.defer()

        try:
            seconds = parse_duration(duration, max_seconds=365 * 86400)
        except ValueError as exc:
            await interaction.followup.send(embed=error_embed("Invalid Duration", str(exc)))
            return

        guild_config = await self.bot.db.ensure_guild_config(interaction.guild.id)
        target = interaction.guild.get_member(user.id) or user
        check = validate_moderation_target(
            interaction.user, target, interaction.guild, guild_config, interaction.guild.me
        )
        if not check.allowed:
            await interaction.followup.send(embed=error_embed("Permission Denied", check.reason or ""))
            return

        clean_reason = sanitize_reason(reason)
        try:
            case = await self.bot.mod_service.ban_user(
                guild=interaction.guild,
                moderator=interaction.user,
                target=target,
                reason=clean_reason,
                delete_seconds=delete_days * 86400,
                duration_seconds=seconds,
                action_name="tempban",
            )
        except discord.HTTPException as exc:
            await interaction.followup.send(embed=error_embed("Tempban Failed", str(exc)))
            return

        await interaction.followup.send(
            embed=success_embed(
                "User Temporarily Banned",
                f"**{user}** (`{user.id}`) banned for **{format_duration(seconds)}**.\n"
                f"**Case:** #{case['guild_case_number']}\n**Reason:** {clean_reason}",
            )
        )

    @app_commands.command(name="softban", description="Ban and immediately unban a user to clear their recent messages.")
    @app_commands.default_permissions(ban_members=True)
    @app_commands.describe(
        user="Member or user to softban",
        reason="Reason for the softban",
        delete_days="Days of message history to delete (1-7)",
    )
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.SENIOR_MODERATOR, "ban_members")
    @require_bot_permissions(ban_members=True)
    async def softban(
        self,
        interaction: discord.Interaction,
        user: discord.User,
        reason: Optional[str] = None,
        delete_days: app_commands.Range[int, 1, 7] = 7,
    ) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        await interaction.response.defer()

        guild_config = await self.bot.db.ensure_guild_config(interaction.guild.id)
        target = interaction.guild.get_member(user.id) or user
        check = validate_moderation_target(
            interaction.user, target, interaction.guild, guild_config, interaction.guild.me
        )
        if not check.allowed:
            await interaction.followup.send(embed=error_embed("Permission Denied", check.reason or ""))
            return

        clean_reason = sanitize_reason(reason)
        try:
            case = await self.bot.mod_service.softban_user(
                guild=interaction.guild,
                moderator=interaction.user,
                target=target,
                reason=clean_reason,
                delete_seconds=delete_days * 86400,
            )
        except discord.HTTPException as exc:
            await interaction.followup.send(embed=error_embed("Softban Failed", str(exc)))
            return

        await interaction.followup.send(
            embed=success_embed(
                "User Softbanned",
                f"**{user}** (`{user.id}`) has been softbanned (last {delete_days}d messages purged).\n"
                f"**Case:** #{case['guild_case_number']}\n**Reason:** {clean_reason}",
            )
        )

    @app_commands.command(name="massban", description="Ban multiple users at once (requires confirmation).")
    @app_commands.default_permissions(ban_members=True)
    @app_commands.describe(
        user_ids="Space or comma-separated user IDs or mentions (max 25)",
        reason="Reason for mass ban",
    )
    @app_commands.checks.cooldown(1, 10.0)
    @require_staff_level(StaffLevel.HEAD_MODERATOR, "ban_members")
    @require_bot_permissions(ban_members=True)
    async def massban(
        self,
        interaction: discord.Interaction,
        user_ids: str,
        reason: Optional[str] = None,
    ) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        ids = parse_user_ids(user_ids, max_ids=25)
        if not ids:
            await interaction.response.send_message(
                embed=error_embed("Invalid Input", "Provide at least one valid user ID or mention."),
                ephemeral=True,
            )
            return

        clean_reason = sanitize_reason(reason, "Mass ban executed by staff.")
        view = ConfirmationView(interaction.user.id)
        await interaction.response.send_message(
            embed=warning_embed(
                "Confirm Mass Ban",
                f"You are about to ban **{len(ids)}** user(s).\n**Reason:** {clean_reason}",
            ),
            view=view,
        )
        await view.wait()
        if view.confirmed is not True:
            if view.confirmed is None:
                await interaction.edit_original_response(
                    embed=warning_embed("Timed Out", "Mass ban confirmation timed out."),
                    view=None,
                )
            return

        guild_config = await self.bot.db.ensure_guild_config(interaction.guild.id)
        banned_count = 0
        skipped: list[str] = []

        for uid in ids:
            target = interaction.guild.get_member(uid) or discord.Object(id=uid)
            check = validate_moderation_target(
                interaction.user, target, interaction.guild, guild_config, interaction.guild.me
            )
            if not check.allowed:
                skipped.append(f"`{uid}` ({check.reason})")
                continue
            try:
                await self.bot.mod_service.ban_user(
                    guild=interaction.guild,
                    moderator=interaction.user,
                    target=target,
                    reason=clean_reason,
                )
                banned_count += 1
            except discord.HTTPException as exc:
                skipped.append(f"`{uid}` ({exc})")

        summary = f"Banned **{banned_count}/{len(ids)}** user(s).\n**Reason:** {clean_reason}"
        if skipped:
            summary += "\n\n**Skipped:**\n" + "\n".join(skipped[:10])
        await interaction.edit_original_response(
            embed=success_embed("Mass Ban Complete", summary),
            view=None,
        )

    @app_commands.command(name="banlist", description="View the paginated list of banned users.")
    @app_commands.default_permissions(ban_members=True)
    @app_commands.checks.cooldown(1, 5.0)
    @require_staff_level(StaffLevel.MODERATOR, "ban_members")
    @require_bot_permissions(ban_members=True)
    async def banlist(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()

        bans = [entry async for entry in interaction.guild.bans(limit=200)]
        if not bans:
            await interaction.followup.send(embed=info_embed("Ban List", "There are no banned users in this server."))
            return

        def build_page(items: list[discord.BanEntry], page: int, total: int) -> discord.Embed:
            lines = [
                f"**{entry.user}** (`{entry.user.id}`) — {entry.reason or 'No reason'}"
                for entry in items
            ]
            embed = info_embed(
                f"Server Ban List ({len(bans)} total)",
                "\n".join(lines),
            )
            embed.set_footer(text=f"Page {page}/{total}")
            return embed

        view = PaginationView(interaction.user.id, bans, page_size=10, embed_builder=build_page)
        await interaction.followup.send(embed=view.build_current_embed(), view=view)

    @app_commands.command(name="baninfo", description="Check ban details for a specific user ID.")
    @app_commands.default_permissions(ban_members=True)
    @app_commands.describe(user_id="Discord user ID to inspect")
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.MODERATOR, "ban_members")
    @require_bot_permissions(ban_members=True)
    async def baninfo(self, interaction: discord.Interaction, user_id: str) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()

        ids = parse_user_ids(user_id, max_ids=1)
        if not ids:
            await interaction.followup.send(embed=error_embed("Invalid User ID", "Provide a valid numeric Discord user ID."))
            return

        try:
            entry = await interaction.guild.fetch_ban(discord.Object(id=ids[0]))
        except discord.NotFound:
            await interaction.followup.send(embed=info_embed("Not Banned", f"User ID `{ids[0]}` is not banned."))
            return
        except discord.HTTPException as exc:
            await interaction.followup.send(embed=error_embed("Lookup Failed", str(exc)))
            return

        embed = info_embed(
            f"Ban Info — {entry.user}",
            f"**User ID:** `{entry.user.id}`\n**Reason:** {entry.reason or 'No reason provided.'}",
        )
        embed.set_thumbnail(url=entry.user.display_avatar.url)
        await interaction.followup.send(embed=embed)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(BanCog(bot))
