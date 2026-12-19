"""Automatic punishment escalation and temporary punishment expiration."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import discord

from database import Database
from services.logging_service import LoggingService
from utils.converters import MAX_TIMEOUT_SECONDS, format_duration

logger = logging.getLogger("modbot.punishment")


class PunishmentService:
    """Evaluates escalation rules and expires temporary punishments."""

    def __init__(self, db: Database, logging_service: LoggingService) -> None:
        self.db = db
        self.logging_service = logging_service
        self._in_flight: set[tuple[int, int]] = set()
        self._lock = asyncio.Lock()

    async def select_rule(
        self, guild_id: int, violation_count: int
    ) -> dict[str, Any]:
        """Select the highest matching escalation rule for a violation count."""
        rules = await self.db.ensure_escalation_rules(guild_id)
        selected = rules[0] if rules else {"action": "warn", "duration_seconds": None}
        for rule in rules:
            if violation_count >= int(rule["violation_count"]):
                selected = rule
        return selected

    async def apply_automod_escalation(
        self,
        guild: discord.Guild,
        member: discord.Member,
        bot_user: discord.ClientUser,
        rule_name: str,
        details: str,
        channel: Optional[discord.abc.GuildChannel | discord.Thread] = None,
    ) -> Optional[dict[str, Any]]:
        """Record an AutoMod violation and apply the configured escalation punishment."""
        key = (guild.id, member.id)
        async with self._lock:
            if key in self._in_flight:
                return None
            self._in_flight.add(key)

        try:
            violation_count = await self.db.record_automod_violation(
                guild.id, member.id, rule_name, details=details
            )
            rule = await self.select_rule(guild.id, violation_count)
            action = str(rule["action"]).lower()
            duration = rule.get("duration_seconds")

            guild_config = await self.db.ensure_guild_config(guild.id)

            # Safeguard: never automatically issue irreversible or severe removals
            # unless explicitly enabled by an administrator.
            if action == "ban" and not guild_config.get("allow_auto_ban", 0):
                action = "timeout"
                duration = 86400
            elif action == "kick" and not guild_config.get("allow_auto_kick", 0):
                action = "timeout"
                duration = 43200

            reason = f"[AutoMod: {rule_name}] {details} (Violation #{violation_count})"

            if action == "warn":
                case = await self.logging_service.log_action(
                    guild=guild,
                    moderator=bot_user,
                    target=member,
                    action="automod_warn",
                    reason=reason,
                    channel=channel,
                    is_automod=True,
                )
                await self.db.add_warning(
                    guild_id=guild.id,
                    user_id=member.id,
                    moderator_id=bot_user.id,
                    moderator_name=str(bot_user),
                    reason=reason,
                    case_id=int(case["guild_case_number"]),
                )
                await self.logging_service.notify_member(
                    guild, member, "automod_warn", reason, str(bot_user), case_number=int(case["guild_case_number"])
                )
                return case

            if action == "timeout":
                secs = min(int(duration or 600), MAX_TIMEOUT_SECONDS)
                until = datetime.now(timezone.utc) + timedelta(seconds=secs)
                try:
                    await member.timeout(until, reason=reason)
                except discord.HTTPException as exc:
                    logger.warning("AutoMod timeout failed for %s: %s", member.id, exc)
                    return None

                case = await self.logging_service.log_action(
                    guild=guild,
                    moderator=bot_user,
                    target=member,
                    action="automod_timeout",
                    reason=reason,
                    duration_seconds=secs,
                    channel=channel,
                    is_automod=True,
                )
                await self.logging_service.notify_member(
                    guild,
                    member,
                    "automod_timeout",
                    reason,
                    str(bot_user),
                    duration_seconds=secs,
                    case_number=int(case["guild_case_number"]),
                )
                return case

            if action == "kick":
                await self.logging_service.notify_member(
                    guild, member, "automod_kick", reason, str(bot_user)
                )
                try:
                    await member.kick(reason=reason)
                except discord.HTTPException as exc:
                    logger.warning("AutoMod kick failed for %s: %s", member.id, exc)
                    return None
                return await self.logging_service.log_action(
                    guild=guild,
                    moderator=bot_user,
                    target=member,
                    action="automod_kick",
                    reason=reason,
                    channel=channel,
                    status="executed",
                    is_automod=True,
                )

            if action == "ban":
                await self.logging_service.notify_member(
                    guild, member, "automod_ban", reason, str(bot_user)
                )
                try:
                    await guild.ban(member, reason=reason, delete_message_days=1)
                except discord.HTTPException as exc:
                    logger.warning("AutoMod ban failed for %s: %s", member.id, exc)
                    return None
                return await self.logging_service.log_action(
                    guild=guild,
                    moderator=bot_user,
                    target=member,
                    action="automod_ban",
                    reason=reason,
                    channel=channel,
                    status="active",
                    is_automod=True,
                )

            return None
        finally:
            async with self._lock:
                self._in_flight.discard(key)

    async def process_expired_punishments(self, bot: discord.Client) -> int:
        """Expire due temporary bans and temporary mutes."""
        due = await self.db.get_due_punishments()
        processed = 0

        for item in due:
            punishment_id = int(item["id"])
            guild_id = int(item["guild_id"])
            user_id = int(item["user_id"])
            ptype = str(item["punishment_type"])
            case_id = item.get("case_id")

            guild = bot.get_guild(guild_id)
            if guild is None:
                await self.db.deactivate_punishment(punishment_id)
                continue

            if ptype == "tempban":
                try:
                    await guild.unban(
                        discord.Object(id=user_id),
                        reason="Temporary ban expired automatically.",
                    )
                    if bot.user:
                        await self.logging_service.log_action(
                            guild=guild,
                            moderator=bot.user,
                            target=discord.Object(id=user_id),
                            action="unban",
                            reason="Temporary ban expired automatically.",
                            status="expired",
                        )
                except discord.NotFound:
                    pass
                except discord.HTTPException as exc:
                    logger.warning("Failed to auto-unban %s in %s: %s", user_id, guild_id, exc)
                    continue

            elif ptype == "tempmute":
                member = guild.get_member(user_id)
                guild_config = await self.db.ensure_guild_config(guild_id)
                mute_role_id = guild_config.get("mute_role_id")
                if member is not None:
                    try:
                        if member.is_timed_out():
                            await member.timeout(None, reason="Temporary mute expired.")
                        if mute_role_id:
                            role = guild.get_role(int(mute_role_id))
                            if role and role in member.roles:
                                await member.remove_roles(role, reason="Temporary mute expired.")
                    except discord.HTTPException as exc:
                        logger.warning("Failed to auto-unmute %s in %s: %s", user_id, guild_id, exc)
                        continue

            if case_id:
                await self.db.update_case_status(guild_id, int(case_id), "expired")
            await self.db.deactivate_punishment(punishment_id)
            processed += 1

        return processed
