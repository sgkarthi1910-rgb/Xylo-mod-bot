"""Moderation logging across dedicated channels and member DM notifications."""

from __future__ import annotations

import logging
from typing import Any, Optional, Union

import discord

from database import Database
from utils.embeds import case_embed, dm_punishment_embed

logger = logging.getLogger("modbot.logging")


class LoggingService:
    """Handles persistent case creation, multi-channel Discord logging, and DMs."""

    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def _select_log_channel_id(
        guild_config: dict[str, Any], action: str, is_automod: bool
    ) -> Optional[int]:
        """Route an event to its dedicated log channel, falling back to mod_log_channel_id."""
        act = action.lower()
        if "raid" in act or "lockdown" in act:
            return (
                guild_config.get("raid_alert_channel_id")
                or guild_config.get("security_alert_channel_id")
                or guild_config.get("mod_log_channel_id")
            )
        if "security" in act or "impersonation" in act or "new_account" in act or "mass_bot" in act:
            return (
                guild_config.get("security_alert_channel_id")
                or guild_config.get("automod_log_channel_id")
                or guild_config.get("mod_log_channel_id")
            )
        if "ban" in act:
            return guild_config.get("ban_log_channel_id") or guild_config.get("mod_log_channel_id")
        if "timeout" in act or "mute" in act:
            return guild_config.get("timeout_log_channel_id") or guild_config.get("mod_log_channel_id")
        if "warn" in act:
            return guild_config.get("warning_log_channel_id") or guild_config.get("mod_log_channel_id")
        if is_automod or act.startswith("automod_"):
            return guild_config.get("automod_log_channel_id") or guild_config.get("mod_log_channel_id")
        return guild_config.get("mod_log_channel_id")

    async def log_action(
        self,
        guild: discord.Guild,
        moderator: Union[discord.Member, discord.User, discord.ClientUser],
        target: Union[discord.Member, discord.User, discord.Object],
        action: str,
        reason: str,
        duration_seconds: Optional[int] = None,
        channel: Optional[discord.abc.GuildChannel | discord.Thread] = None,
        status: str = "active",
        is_automod: bool = False,
        severity: Optional[str] = None,
        confidence: Optional[float] = None,
        evidence: Optional[str] = None,
        extra_fields: Optional[dict[str, str]] = None,
    ) -> dict[str, Any]:
        """Record a moderation case in SQLite and dispatch it to the appropriate log channel."""
        target_name = getattr(target, "display_name", None) or getattr(
            target, "name", f"User {target.id}"
        )
        if hasattr(target, "discriminator") and getattr(target, "discriminator", "0") != "0":
            target_name = f"{target.name}#{target.discriminator}"

        mod_name = getattr(moderator, "display_name", None) or getattr(
            moderator, "name", f"User {moderator.id}"
        )

        case = await self.db.create_case(
            guild_id=guild.id,
            moderator_id=moderator.id,
            moderator_name=str(mod_name),
            target_id=target.id,
            target_name=str(target_name),
            action=action,
            reason=reason,
            duration_seconds=duration_seconds,
            channel_id=channel.id if channel else None,
            status=status,
            severity=severity,
            confidence=confidence,
            evidence=evidence,
        )

        act_lower = action.lower()
        if is_automod or act_lower.startswith("automod_"):
            act_category = "automod"
        elif any(k in act_lower for k in ("raid", "lockdown", "security", "impersonation")):
            act_category = "security"
        else:
            act_category = "moderation"

        await self.db.record_activity_log(
            guild_id=guild.id,
            category=act_category,
            event_type=action,
            actor_id=moderator.id,
            target_id=target.id,
            channel_id=channel.id if channel else None,
            after_state=f"Case #{case['guild_case_number']} | {reason}",
            evidence_metadata=evidence,
        )

        guild_config = await self.db.ensure_guild_config(guild.id)
        log_channel_id = self._select_log_channel_id(guild_config, action, is_automod)

        if log_channel_id:
            log_channel = guild.get_channel(int(log_channel_id))
            if isinstance(log_channel, discord.TextChannel):
                embed = case_embed(case)
                if extra_fields:
                    for name, val in extra_fields.items():
                        embed.add_field(name=name, value=val, inline=True)
                try:
                    msg = await log_channel.send(embed=embed)
                    await self.db.set_case_log_message(
                        guild.id, int(case["guild_case_number"]), msg.id
                    )
                    case["log_message_id"] = msg.id
                except discord.HTTPException as exc:
                    logger.warning(
                        "Failed to send mod log to channel %s in guild %s: %s",
                        log_channel_id,
                        guild.id,
                        exc,
                    )

        return case

    async def send_alert_embed(
        self,
        guild: discord.Guild,
        channel_key: str,
        embed: discord.Embed,
    ) -> None:
        """Send an alert embed to a specific configured channel (with mod-log fallback)."""
        guild_config = await self.db.ensure_guild_config(guild.id)
        channel_id = guild_config.get(channel_key) or guild_config.get("mod_log_channel_id")
        if not channel_id:
            return
        channel = guild.get_channel(int(channel_id))
        if isinstance(channel, discord.TextChannel):
            try:
                await channel.send(embed=embed)
            except discord.HTTPException as exc:
                logger.warning("Failed to send alert to %s: %s", channel_id, exc)

    async def update_case_log(
        self, guild: discord.Guild, case: dict[str, Any]
    ) -> None:
        """Update an existing moderation log message in Discord if present."""
        log_message_id = case.get("log_message_id")
        if not log_message_id:
            return

        guild_config = await self.db.ensure_guild_config(guild.id)
        channel_id = self._select_log_channel_id(
            guild_config, str(case.get("action", "")), str(case.get("action", "")).startswith("automod_")
        )
        if not channel_id:
            return

        log_channel = guild.get_channel(int(channel_id))
        if isinstance(log_channel, discord.TextChannel):
            try:
                msg = await log_channel.fetch_message(int(log_message_id))
                await msg.edit(embed=case_embed(case))
            except discord.HTTPException as exc:
                logger.debug("Could not edit log message %s: %s", log_message_id, exc)

    async def notify_member(
        self,
        guild: discord.Guild,
        target: Union[discord.Member, discord.User],
        action: str,
        reason: str,
        moderator_name: str,
        duration_seconds: Optional[int] = None,
        case_number: Optional[int] = None,
    ) -> bool:
        """Send a DM notification to the target user if enabled and DMs are open."""
        if getattr(target, "bot", False):
            return False

        guild_config = await self.db.ensure_guild_config(guild.id)
        if not guild_config.get("dm_notifications", 1):
            return False

        embed = dm_punishment_embed(
            guild_name=guild.name,
            action=action,
            reason=reason,
            moderator_name=moderator_name,
            duration_seconds=duration_seconds,
            case_number=case_number,
        )
        try:
            await target.send(embed=embed)
            return True
        except discord.HTTPException as exc:
            logger.warning(
                "Could not DM embed to user %s (%s) for %s in guild %s: %s",
                target,
                target.id,
                action,
                guild.id,
                exc,
            )
            try:
                await target.send(
                    f"⚠️ **Moderation Notice — {guild.name}**\n"
                    f"**Action:** {action.replace('_', ' ').title()}\n"
                    f"**Reason:** {reason[:1500]}"
                )
                return True
            except discord.HTTPException as exc2:
                logger.warning(
                    "Plain-text DM also failed for user %s (%s): %s",
                    target,
                    target.id,
                    exc2,
                )
                return False
