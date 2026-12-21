"""Server configuration slash commands for roles, logs, and escalation rules."""

from __future__ import annotations

from typing import Literal, Optional

import discord
from discord import app_commands
from discord.ext import commands

from utils.checks import require_staff_level
from utils.converters import format_duration, parse_duration
from utils.embeds import error_embed, info_embed, success_embed
from utils.permissions import StaffLevel


class ConfigurationCog(commands.Cog, name="Configuration"):
    """Commands for configuring staff roles, log channels, DMs, and escalation rules."""

    config_group = app_commands.Group(
        name="config",
        description="Configure moderation bot settings for this server.",
        default_permissions=discord.Permissions(administrator=True),
    )

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @config_group.command(name="view", description="View current server moderation configuration.")
    @require_staff_level(StaffLevel.LEADER)
    async def view(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        cfg = await self.bot.db.ensure_guild_config(interaction.guild.id)
        rules = await self.bot.db.ensure_escalation_rules(interaction.guild.id)

        def fmt_role(rid: Optional[int]) -> str:
            return f"<@&{rid}> (`{rid}`)" if rid else "Not configured"

        def fmt_chan(cid: Optional[int]) -> str:
            return f"<#{cid}> (`{cid}`)" if cid else "Not configured"

        embed = info_embed(f"Server Configuration — {interaction.guild.name}")
        embed.add_field(
            name="Log & Mute Settings",
            value=(
                f"Mod Log Channel: {fmt_chan(cfg.get('mod_log_channel_id'))}\n"
                f"AutoMod Log Channel: {fmt_chan(cfg.get('automod_log_channel_id'))}\n"
                f"Mute Role: {fmt_role(cfg.get('mute_role_id'))}\n"
                f"DM Notifications: **{'Enabled' if cfg.get('dm_notifications', 1) else 'Disabled'}**\n"
                f"Auto-Kick Safeguard: **{'Allowed' if cfg.get('allow_auto_kick') else 'Protected (Timeout)'}**\n"
                f"Auto-Ban Safeguard: **{'Allowed' if cfg.get('allow_auto_ban') else 'Protected (Timeout)'}**"
            ),
            inline=False,
        )
        embed.add_field(
            name="Staff Role Hierarchy",
            value=(
                f"1. Server Owner: <@{interaction.guild.owner_id}>\n"
                f"2. Leader: {fmt_role(cfg.get('leader_role_id'))}\n"
                f"3. Head Moderator: {fmt_role(cfg.get('head_mod_role_id'))}\n"
                f"4. Senior Moderator: {fmt_role(cfg.get('senior_mod_role_id'))}\n"
                f"5. Moderator: {fmt_role(cfg.get('moderator_role_id'))}\n"
                f"6. Trial Moderator: {fmt_role(cfg.get('trial_mod_role_id'))}"
            ),
            inline=False,
        )
        rule_lines = [
            f"Violation #{r['violation_count']}: **{str(r['action']).upper()}**"
            + (f" ({format_duration(r['duration_seconds'])})" if r.get("duration_seconds") else "")
            for r in rules
        ]
        embed.add_field(
            name="Punishment Escalation Rules",
            value="\n".join(rule_lines) if rule_lines else "Default rules active",
            inline=False,
        )
        await interaction.followup.send(embed=embed)

    @config_group.command(name="log_channel", description="Set the moderation log channel.")
    @app_commands.describe(channel="Text channel for moderation logs")
    @require_staff_level(StaffLevel.LEADER)
    async def log_channel(
        self, interaction: discord.Interaction, channel: discord.TextChannel
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        await self.bot.db.update_guild_config(interaction.guild.id, mod_log_channel_id=channel.id)
        await interaction.followup.send(
            embed=success_embed("Log Channel Set", f"Moderation logs will be sent to {channel.mention}.")
        )

    @config_group.command(name="automod_channel", description="Set a dedicated AutoMod log channel.")
    @app_commands.describe(channel="Text channel for AutoMod logs")
    @require_staff_level(StaffLevel.LEADER)
    async def automod_channel(
        self, interaction: discord.Interaction, channel: discord.TextChannel
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        await self.bot.db.update_guild_config(interaction.guild.id, automod_log_channel_id=channel.id)
        await interaction.followup.send(
            embed=success_embed("AutoMod Channel Set", f"AutoMod logs will be sent to {channel.mention}.")
        )

    @config_group.command(name="dedicated_log", description="Configure dedicated log & alert channels (warnings, timeouts, bans, raids, security).")
    @app_commands.describe(log_type="Type of log channel", channel="Target text channel")
    @require_staff_level(StaffLevel.LEADER)
    async def dedicated_log(
        self,
        interaction: discord.Interaction,
        log_type: Literal[
            "automod_logs",
            "warning_logs",
            "timeout_logs",
            "ban_logs",
            "raid_alerts",
            "security_alerts",
        ],
        channel: discord.TextChannel,
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        col_map = {
            "automod_logs": "automod_log_channel_id",
            "warning_logs": "warning_log_channel_id",
            "timeout_logs": "timeout_log_channel_id",
            "ban_logs": "ban_log_channel_id",
            "raid_alerts": "raid_alert_channel_id",
            "security_alerts": "security_alert_channel_id",
        }
        await self.bot.db.update_guild_config(interaction.guild.id, **{col_map[log_type]: channel.id})
        await interaction.followup.send(
            embed=success_embed("Dedicated Log Channel Set", f"`{log_type}` mapped to {channel.mention}.")
        )

    @config_group.command(name="mute_role", description="Set an optional Mute role for /mute and /tempmute.")
    @app_commands.describe(role="Role to assign when muting members")
    @require_staff_level(StaffLevel.LEADER)
    async def mute_role(self, interaction: discord.Interaction, role: discord.Role) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        await self.bot.db.update_guild_config(interaction.guild.id, mute_role_id=role.id)
        await interaction.followup.send(
            embed=success_embed("Mute Role Set", f"Mute role configured to {role.mention}.")
        )

    @config_group.command(name="staff_role", description="Assign a Discord role ID to a staff hierarchy rank.")
    @app_commands.describe(rank="Staff hierarchy rank", role="Discord role to assign")
    @require_staff_level(StaffLevel.LEADER)
    async def staff_role(
        self,
        interaction: discord.Interaction,
        rank: Literal["leader", "head_mod", "senior_mod", "moderator", "trial_mod"],
        role: discord.Role,
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        column_map = {
            "leader": "leader_role_id",
            "head_mod": "head_mod_role_id",
            "senior_mod": "senior_mod_role_id",
            "moderator": "moderator_role_id",
            "trial_mod": "trial_mod_role_id",
        }
        await self.bot.db.update_guild_config(interaction.guild.id, **{column_map[rank]: role.id})
        await interaction.followup.send(
            embed=success_embed("Staff Role Updated", f"**{rank}** mapped to {role.mention} (`{role.id}`).")
        )

    @config_group.command(name="dm_notifications", description="Enable or disable DM notifications for punished members.")
    @app_commands.describe(enabled="True to enable DMs, False to disable")
    @require_staff_level(StaffLevel.LEADER)
    async def dm_notifications(self, interaction: discord.Interaction, enabled: bool) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        await self.bot.db.update_guild_config(
            interaction.guild.id, dm_notifications=1 if enabled else 0
        )
        await interaction.followup.send(
            embed=success_embed(
                "DM Notifications Updated",
                f"Member DM notifications are now **{'ENABLED' if enabled else 'DISABLED'}**.",
            )
        )

    @config_group.command(name="auto_safeguards", description="Configure whether AutoMod can automatically kick or ban.")
    @app_commands.describe(
        allow_auto_kick="Allow automatic kicks on escalation",
        allow_auto_ban="Allow automatic bans on escalation",
    )
    @require_staff_level(StaffLevel.SERVER_OWNER)
    async def auto_safeguards(
        self,
        interaction: discord.Interaction,
        allow_auto_kick: bool,
        allow_auto_ban: bool,
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        await self.bot.db.update_guild_config(
            interaction.guild.id,
            allow_auto_kick=1 if allow_auto_kick else 0,
            allow_auto_ban=1 if allow_auto_ban else 0,
        )
        await interaction.followup.send(
            embed=success_embed(
                "AutoMod Safeguards Updated",
                f"Auto-Kick: **{'Allowed' if allow_auto_kick else 'Blocked'}**\n"
                f"Auto-Ban: **{'Allowed' if allow_auto_ban else 'Blocked'}**",
            )
        )

    @config_group.command(name="escalation", description="Customize an automatic punishment escalation threshold.")
    @app_commands.describe(
        violation_count="Violation number (e.g. 1, 2, 3, 4)",
        action="Punishment action to apply",
        duration="Duration for timeout (e.g. 10m, 1h, 1d)",
    )
    @require_staff_level(StaffLevel.LEADER)
    async def escalation(
        self,
        interaction: discord.Interaction,
        violation_count: app_commands.Range[int, 1, 20],
        action: Literal["warn", "timeout", "kick", "ban"],
        duration: Optional[str] = None,
    ) -> None:
        assert interaction.guild is not None
        duration_secs: Optional[int] = None
        if action == "timeout":
            if not duration:
                await interaction.response.send_message(
                    embed=error_embed("Duration Required", "Timeout escalation rules require a duration (e.g. `10m`, `1h`)."),
                    ephemeral=True,
                )
                return
            try:
                duration_secs = parse_duration(duration, max_seconds=28 * 86400)
            except ValueError as exc:
                await interaction.response.send_message(embed=error_embed("Invalid Duration", str(exc)), ephemeral=True)
                return

        await self.bot.db.set_escalation_rule(
            interaction.guild.id, int(violation_count), action, duration_secs
        )
        await interaction.response.send_message(
            embed=success_embed(
                "Escalation Rule Saved",
                f"Violation **#{violation_count}** → **{action.upper()}**"
                + (f" ({format_duration(duration_secs)})" if duration_secs else ""),
            )
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ConfigurationCog(bot))
