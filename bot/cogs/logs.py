"""Background punishment expiration task, audit log integration, and moderation dashboard."""

from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils.checks import require_staff_level
from utils.embeds import info_embed
from utils.permissions import StaffLevel

logger = logging.getLogger("modbot.logs")


class LogsCog(commands.Cog, name="Logs & Dashboard"):
    """Manages temporary punishment expiration, audit integration, and the mod dashboard."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.expire_punishments_loop.start()

    async def cog_unload(self) -> None:
        self.expire_punishments_loop.cancel()

    @tasks.loop(seconds=30)
    async def expire_punishments_loop(self) -> None:
        try:
            count = await self.bot.punishment_service.process_expired_punishments(self.bot)
            if count:
                logger.info("Expired %d temporary punishment(s).", count)
        except Exception as exc:
            logger.exception("Error in punishment expiration loop: %s", exc)

    @expire_punishments_loop.before_loop
    async def before_expire_loop(self) -> None:
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_member_ban(self, guild: discord.Guild, user: discord.User) -> None:
        """Record external bans from Discord Audit Logs if not initiated by the bot."""
        if not guild.me or not guild.me.guild_permissions.view_audit_log or not self.bot.user:
            return
        try:
            async for entry in guild.audit_logs(limit=3, action=discord.AuditLogAction.ban):
                if entry.target and entry.target.id == user.id:
                    if entry.user and entry.user.id == self.bot.user.id:
                        return
                    await self.bot.logging_service.log_action(
                        guild=guild,
                        moderator=entry.user or self.bot.user,
                        target=user,
                        action="audit_ban",
                        reason=entry.reason or "Manual ban via Discord UI (Audit Log)",
                    )
                    return
        except discord.HTTPException:
            return

    @app_commands.command(name="dashboard", description="Display the server moderation dashboard.")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.cooldown(1, 5.0)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR)
    async def dashboard(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()

        guild_cfg = await self.bot.db.ensure_guild_config(interaction.guild.id)
        automod_cfg = await self.bot.db.ensure_automod_config(interaction.guild.id)
        recent_cases = await self.bot.db.get_guild_cases(interaction.guild.id, limit=5)

        total_cases_row = await self.bot.db.fetchone(
            "SELECT COUNT(*) AS cnt FROM moderation_cases WHERE guild_id = ?",
            (interaction.guild.id,),
        )
        active_temp_row = await self.bot.db.fetchone(
            "SELECT COUNT(*) AS cnt FROM active_punishments WHERE guild_id = ? AND active = 1",
            (interaction.guild.id,),
        )

        embed = info_embed(
            f"Moderation Dashboard — {interaction.guild.name}",
            "Overview of server moderation, AutoMod status, and recent cases.",
        )
        embed.add_field(
            name="Statistics",
            value=(
                f"Total Cases: **{total_cases_row['cnt'] if total_cases_row else 0}**\n"
                f"Active Temp Punishments: **{active_temp_row['cnt'] if active_temp_row else 0}**\n"
                f"AutoMod: **{'Enabled' if automod_cfg.get('enabled') else 'Disabled'}**"
            ),
            inline=True,
        )
        mod_log = f"<#{guild_cfg['mod_log_channel_id']}>" if guild_cfg.get("mod_log_channel_id") else "Not set"
        am_log = f"<#{guild_cfg['automod_log_channel_id']}>" if guild_cfg.get("automod_log_channel_id") else "Fallback to Mod Log"
        embed.add_field(
            name="Channels",
            value=f"Mod Log: {mod_log}\nAutoMod Log: {am_log}",
            inline=True,
        )

        if recent_cases:
            recent_lines = [
                f"`#{c['guild_case_number']}` **{str(c['action']).upper()}** — {c['target_name']} ({c['reason'][:45]})"
                for c in recent_cases
            ]
            embed.add_field(name="Recent Cases", value="\n".join(recent_lines), inline=False)

        await interaction.followup.send(embed=embed)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(LogsCog(bot))
