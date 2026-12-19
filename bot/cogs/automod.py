"""Automatic moderation listener and configuration commands."""

from __future__ import annotations

from typing import Literal, Optional

import discord
from discord import app_commands
from discord.ext import commands

from services.automod_service import AutoModService
from utils.checks import require_staff_level
from utils.embeds import error_embed, info_embed, success_embed, warning_embed
from utils.permissions import StaffLevel

AUTOMOD_FEATURES = (
    "enabled",
    "anti_spam",
    "anti_flood",
    "duplicate_detection",
    "mention_spam",
    "emoji_spam",
    "suspicious_links",
    "invite_links",
    "bad_words",
    "excessive_caps",
    "repeated_chars",
    "new_account_protection",
    "raid_detection",
    "auto_escalation",
)


class AutoModCog(commands.Cog, name="AutoMod"):
    """Real-time AutoMod listeners and slash command controls."""

    automod_group = app_commands.Group(
        name="automod",
        description="Configure and inspect automatic moderation features.",
    )

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or not isinstance(message.author, discord.Member):
            return
        if message.author.bot:
            return

        config = await self.bot.db.ensure_automod_config(message.guild.id)
        if AutoModService.is_exempt(message.author, message.channel.id, config):
            return

        mention_count = len(message.mentions) + len(message.role_mentions) + (
            1 if message.mention_everyone else 0
        )
        match = self.bot.automod_service.check_message_rules(
            guild_id=message.guild.id,
            user_id=message.author.id,
            content=message.content or "",
            mention_count=mention_count,
            config=config,
        )
        if match is None:
            return

        if match.delete_message:
            try:
                await message.delete()
            except discord.HTTPException:
                pass

        if config.get("auto_escalation", 1) and self.bot.user:
            await self.bot.punishment_service.apply_automod_escalation(
                guild=message.guild,
                member=message.author,
                bot_user=self.bot.user,
                rule_name=match.rule_name,
                details=match.details,
                channel=message.channel,
            )
        elif self.bot.user:
            await self.bot.logging_service.log_action(
                guild=message.guild,
                moderator=self.bot.user,
                target=message.author,
                action=f"automod_{match.rule_name}",
                reason=match.details,
                channel=message.channel,
                is_automod=True,
            )

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if member.bot:
            return
        config = await self.bot.db.ensure_automod_config(member.guild.id)
        matches = self.bot.automod_service.check_member_join(
            guild_id=member.guild.id,
            account_created_at=member.created_at,
            config=config,
        )
        if not matches or not self.bot.user:
            return

        for match in matches:
            await self.bot.logging_service.log_action(
                guild=member.guild,
                moderator=self.bot.user,
                target=member,
                action=f"automod_{match.rule_name}",
                reason=match.details,
                is_automod=True,
            )

    @automod_group.command(name="status", description="View current AutoMod feature toggles and thresholds.")
    @require_staff_level(StaffLevel.MODERATOR)
    async def status(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        cfg = await self.bot.db.ensure_automod_config(interaction.guild.id)

        toggle_lines = [
            f"`{feat}`: {'🟢 ON' if cfg.get(feat, 0) else '🔴 OFF'}"
            for feat in AUTOMOD_FEATURES
        ]
        embed = info_embed(
            f"AutoMod Status — {interaction.guild.name}",
            "\n".join(toggle_lines),
        )
        embed.add_field(
            name="Thresholds",
            value=(
                f"Spam: `{cfg['spam_threshold']}` msgs / `{cfg['spam_window_seconds']}s`\n"
                f"Flood: `{cfg['flood_threshold']}` msgs / `{cfg['flood_window_seconds']}s`\n"
                f"Mentions: `{cfg['mention_limit']}` | Emojis: `{cfg['emoji_limit']}`\n"
                f"Caps: `{cfg['caps_percentage']}%` (min `{cfg['caps_min_length']}` chars)\n"
                f"Repeated chars: `{cfg['repeated_char_limit']}`\n"
                f"Min account age: `{cfg['min_account_age_hours']}h`\n"
                f"Raid: `{cfg['raid_join_threshold']}` joins / `{cfg['raid_window_seconds']}s`"
            ),
            inline=False,
        )
        embed.add_field(
            name="Lists",
            value=(
                f"Bad words: `{len(cfg['bad_words_list'])}` | "
                f"Allowed domains: `{len(cfg['allowed_domains'])}` | "
                f"Ignored channels: `{len(cfg['ignored_channels'])}` | "
                f"Ignored roles: `{len(cfg['ignored_roles'])}`"
            ),
            inline=False,
        )
        await interaction.response.send_message(embed=embed)

    @automod_group.command(name="toggle", description="Enable or disable an AutoMod feature independently.")
    @app_commands.describe(feature="AutoMod feature name", enabled="True to enable, False to disable")
    @require_staff_level(StaffLevel.LEADER)
    async def toggle(
        self,
        interaction: discord.Interaction,
        feature: Literal[
            "enabled",
            "anti_spam",
            "anti_flood",
            "duplicate_detection",
            "mention_spam",
            "emoji_spam",
            "suspicious_links",
            "invite_links",
            "bad_words",
            "excessive_caps",
            "repeated_chars",
            "new_account_protection",
            "raid_detection",
            "auto_escalation",
        ],
        enabled: bool,
    ) -> None:
        assert interaction.guild is not None
        await self.bot.db.update_automod_config(
            interaction.guild.id, **{feature: 1 if enabled else 0}
        )
        await interaction.response.send_message(
            embed=success_embed(
                "AutoMod Updated",
                f"`{feature}` is now **{'ENABLED' if enabled else 'DISABLED'}**.",
            )
        )

    @automod_group.command(name="badword_add", description="Add a word to the AutoMod bad-word filter.")
    @app_commands.describe(word="Word or phrase to block")
    @require_staff_level(StaffLevel.HEAD_MODERATOR)
    async def badword_add(self, interaction: discord.Interaction, word: str) -> None:
        assert interaction.guild is not None
        cleaned = word.strip().lower()
        if not cleaned:
            await interaction.response.send_message(embed=error_embed("Invalid Word", "Provide a non-empty word."), ephemeral=True)
            return
        cfg = await self.bot.db.ensure_automod_config(interaction.guild.id)
        words: list[str] = list(cfg["bad_words_list"])
        if cleaned in words:
            await interaction.response.send_message(embed=warning_embed("Already Listed", f"`{cleaned}` is already filtered."), ephemeral=True)
            return
        words.append(cleaned)
        await self.bot.db.update_automod_config(interaction.guild.id, bad_words_list=words)
        await interaction.response.send_message(
            embed=success_embed("Bad Word Added", f"Added `{cleaned}` to the AutoMod word filter.")
        )

    @automod_group.command(name="badword_remove", description="Remove a word from the AutoMod bad-word filter.")
    @app_commands.describe(word="Word to remove")
    @require_staff_level(StaffLevel.HEAD_MODERATOR)
    async def badword_remove(self, interaction: discord.Interaction, word: str) -> None:
        assert interaction.guild is not None
        cleaned = word.strip().lower()
        cfg = await self.bot.db.ensure_automod_config(interaction.guild.id)
        words: list[str] = [w for w in cfg["bad_words_list"] if w.lower() != cleaned]
        await self.bot.db.update_automod_config(interaction.guild.id, bad_words_list=words)
        await interaction.response.send_message(
            embed=success_embed("Bad Word Removed", f"Removed `{cleaned}` from the AutoMod word filter.")
        )

    @automod_group.command(name="allow_domain", description="Allow or remove a domain from suspicious-link filtering.")
    @app_commands.describe(domain="Domain name (e.g. github.com)", allow="True to allow, False to remove")
    @require_staff_level(StaffLevel.HEAD_MODERATOR)
    async def allow_domain(
        self, interaction: discord.Interaction, domain: str, allow: bool = True
    ) -> None:
        assert interaction.guild is not None
        cleaned = domain.strip().lower().lstrip(".")
        cfg = await self.bot.db.ensure_automod_config(interaction.guild.id)
        domains: list[str] = list(cfg["allowed_domains"])
        if allow and cleaned not in domains:
            domains.append(cleaned)
        elif not allow:
            domains = [d for d in domains if d != cleaned]
        await self.bot.db.update_automod_config(interaction.guild.id, allowed_domains=domains)
        await interaction.response.send_message(
            embed=success_embed(
                "Domain List Updated",
                f"`{cleaned}` {'added to' if allow else 'removed from'} allowed domains.",
            )
        )

    @automod_group.command(name="ignore_channel", description="Toggle AutoMod exemption for a text channel.")
    @app_commands.describe(channel="Channel to exempt or un-exempt")
    @require_staff_level(StaffLevel.HEAD_MODERATOR)
    async def ignore_channel(
        self, interaction: discord.Interaction, channel: discord.TextChannel
    ) -> None:
        assert interaction.guild is not None
        cfg = await self.bot.db.ensure_automod_config(interaction.guild.id)
        channels: list[int] = [int(c) for c in cfg["ignored_channels"]]
        if channel.id in channels:
            channels.remove(channel.id)
            msg = f"{channel.mention} is no longer ignored by AutoMod."
        else:
            channels.append(channel.id)
            msg = f"{channel.mention} is now ignored by AutoMod."
        await self.bot.db.update_automod_config(interaction.guild.id, ignored_channels=channels)
        await interaction.response.send_message(embed=success_embed("Ignored Channels Updated", msg))

    @automod_group.command(name="ignore_role", description="Toggle AutoMod exemption for a role.")
    @app_commands.describe(role="Role to exempt or un-exempt")
    @require_staff_level(StaffLevel.HEAD_MODERATOR)
    async def ignore_role(self, interaction: discord.Interaction, role: discord.Role) -> None:
        assert interaction.guild is not None
        cfg = await self.bot.db.ensure_automod_config(interaction.guild.id)
        roles: list[int] = [int(r) for r in cfg["ignored_roles"]]
        if role.id in roles:
            roles.remove(role.id)
            msg = f"{role.mention} is no longer ignored by AutoMod."
        else:
            roles.append(role.id)
            msg = f"{role.mention} is now ignored by AutoMod."
        await self.bot.db.update_automod_config(interaction.guild.id, ignored_roles=roles)
        await interaction.response.send_message(embed=success_embed("Ignored Roles Updated", msg))

    @automod_group.command(name="threshold", description="Update numeric thresholds for AutoMod rules.")
    @app_commands.describe(setting="Threshold setting name", value="New integer value")
    @require_staff_level(StaffLevel.LEADER)
    async def threshold(
        self,
        interaction: discord.Interaction,
        setting: Literal[
            "spam_threshold",
            "spam_window_seconds",
            "flood_threshold",
            "flood_window_seconds",
            "mention_limit",
            "emoji_limit",
            "caps_percentage",
            "caps_min_length",
            "repeated_char_limit",
            "min_account_age_hours",
            "raid_join_threshold",
            "raid_window_seconds",
        ],
        value: app_commands.Range[int, 1, 1000],
    ) -> None:
        assert interaction.guild is not None
        await self.bot.db.update_automod_config(interaction.guild.id, **{setting: int(value)})
        await interaction.response.send_message(
            embed=success_embed("Threshold Updated", f"`{setting}` set to **{value}**.")
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AutoModCog(bot))
