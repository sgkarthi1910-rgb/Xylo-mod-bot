"""Moderation logging and member DM notification service."""

from __future__ import annotations

import logging
from typing import Any, Optional, Union

import discord

from database import Database
from utils.embeds import case_embed, dm_punishment_embed

logger = logging.getLogger("modbot.logging")


class LoggingService:
    """Handles persistent case creation, Discord log channel posting, and DM notifications."""

    def __init__(self, db: Database) -> None:
        self.db = db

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
    ) -> dict[str, Any]:
        """Record a moderation case in SQLite and dispatch it to the configured log channel."""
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
        )

        guild_config = await self.db.ensure_guild_config(guild.id)
        log_channel_id = (
            guild_config.get("automod_log_channel_id") or guild_config.get("mod_log_channel_id")
            if is_automod
            else guild_config.get("mod_log_channel_id")
        )

        if log_channel_id:
            log_channel = guild.get_channel(int(log_channel_id))
            if isinstance(log_channel, discord.TextChannel):
                try:
                    msg = await log_channel.send(embed=case_embed(case))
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

    async def update_case_log(
        self, guild: discord.Guild, case: dict[str, Any]
    ) -> None:
        """Update an existing moderation log message in Discord if present."""
        log_message_id = case.get("log_message_id")
        if not log_message_id:
            return

        guild_config = await self.db.ensure_guild_config(guild.id)
        channel_id = guild_config.get("mod_log_channel_id")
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
        except (discord.Forbidden, discord.HTTPException):
            return False
