"""Intelligent violation scoring, escalation, and punishment/lockdown expiration."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import discord

from database import Database
from services.logging_service import LoggingService
from utils.converters import MAX_TIMEOUT_SECONDS
from utils.embeds import info_embed, warning_embed

logger = logging.getLogger("modbot.punishment")

SEVERITY_WEIGHTS: dict[str, float] = {
    "low": 0.5,
    "medium": 1.0,
    "high": 2.0,
    "critical": 3.0,
}


class PunishmentService:
    """Evaluates violation scores, prevents duplicate incidents, and expires punishments."""

    def __init__(self, db: Database, logging_service: LoggingService) -> None:
        self.db = db
        self.logging_service = logging_service
        self._in_flight: set[tuple[int, int]] = set()
        self._recent_incidents: dict[tuple[int, int, str], float] = {}
        self._lock = asyncio.Lock()

    async def select_rule(
        self, guild_id: int, violation_count: int
    ) -> dict[str, Any]:
        """Select the highest matching escalation rule for a violation count/score."""
        rules = await self.db.ensure_escalation_rules(guild_id)
        selected = rules[0] if rules else {"action": "warn", "duration_seconds": None}
        for rule in rules:
            if violation_count >= int(rule["violation_count"]):
                selected = rule
        return selected

    def is_duplicate_incident(
        self, guild_id: int, user_id: int, incident_hash: str, ttl_seconds: float = 15.0
    ) -> bool:
        """Prevent issuing duplicate warnings/punishments for the same incident."""
        now = time.monotonic()
        # Prune expired entries
        expired = [k for k, ts in self._recent_incidents.items() if now - ts > ttl_seconds]
        for k in expired:
            self._recent_incidents.pop(k, None)

        key = (guild_id, user_id, incident_hash)
        if key in self._recent_incidents:
            return True
        self._recent_incidents[key] = now
        return False

    async def apply_automod_escalation(
        self,
        guild: discord.Guild,
        member: discord.Member,
        bot_user: discord.ClientUser,
        rule_name: str,
        details: str,
        category: str = "spam",
        severity: str = "medium",
        confidence: float = 1.0,
        evidence: Optional[str] = None,
        incident_hash: Optional[str] = None,
        channel: Optional[discord.abc.GuildChannel | discord.Thread] = None,
        violation_count: int = 1,
        detected_terms: tuple[str, ...] = (),
        message_deleted: bool = False,
    ) -> Optional[dict[str, Any]]:
        """Score violation(s), check confidence & duplicates, and apply consolidated escalation."""
        if incident_hash and self.is_duplicate_incident(guild.id, member.id, incident_hash):
            return None

        violation_count = max(1, int(violation_count))
        automod_cfg = await self.db.ensure_automod_config(guild.id)
        min_confidence = float(automod_cfg.get("confidence_threshold", 0.65))

        # Safeguard: do not punish uncertain detections; log a security/automod alert only
        if confidence < min_confidence:
            return await self.logging_service.log_action(
                guild=guild,
                moderator=bot_user,
                target=member,
                action="automod_review",
                reason=f"[Low-Confidence {rule_name}] {details}",
                channel=channel,
                status="review",
                is_automod=True,
                severity=severity,
                confidence=confidence,
                evidence=evidence,
                notify_target=message_deleted,
                detected_content=", ".join(detected_terms[:15]) if detected_terms else None,
            )

        key = (guild.id, member.id)
        async with self._lock:
            if key in self._in_flight:
                return None
            self._in_flight.add(key)

        try:
            base_weight = SEVERITY_WEIGHTS.get(severity, 1.0)
            score_delta = base_weight * violation_count
            decay_hours = int(automod_cfg.get("violation_decay_hours", 24))
            new_score, _ = await self.db.update_member_score(
                guild.id, member.id, score_delta, decay_hours=decay_hours
            )

            await self.db.record_automod_violation(
                guild_id=guild.id,
                user_id=member.id,
                rule_name=rule_name,
                category=category,
                severity=severity,
                confidence=confidence,
                score_delta=score_delta,
                details=details,
                evidence=evidence,
                incident_hash=incident_hash,
            )

            effective_level = max(1, round(new_score))
            rule = await self.select_rule(guild.id, effective_level)
            action = str(rule["action"]).lower()
            duration = rule.get("duration_seconds")

            guild_config = await self.db.ensure_guild_config(guild.id)

            # Safeguard: never automatically kick or ban unless explicitly enabled
            if action == "ban" and not guild_config.get("allow_auto_ban", 0):
                action = "timeout"
                duration = 7200
            elif action == "kick" and not guild_config.get("allow_auto_kick", 0):
                action = "timeout"
                duration = 7200

            active_warns = await self.db.get_warnings(guild.id, member.id, active_only=True)
            applied_warns = violation_count if action == "warn" else 0
            warn_count = len(active_warns) + applied_warns
            print(
                f"[DM DEBUG] Warning calculated | user_id={member.id} | rule={rule_name} | "
                f"score={new_score:.1f} | violation_count={violation_count} | "
                f"total_warnings={warn_count} | action={action}"
            )
            extra: dict[str, str] = {
                "Violation Score": f"{new_score:.1f}",
                "Total Violations": str(violation_count),
                "Warning Count": str(warn_count),
            }
            if detected_terms:
                extra["Detected Terms"] = "\n".join(f"- {t}" for t in detected_terms[:15])
            if applied_warns:
                extra["Warnings Applied"] = str(applied_warns)
            if message_deleted:
                extra["Message Action"] = "Deleted"

            reason = f"[AutoMod: {rule_name}] {details} (Score: {new_score:.1f})"

            detected_summary = ", ".join(detected_terms[:15]) if detected_terms else None

            if action == "timeout":
                secs = min(int(duration or 300), MAX_TIMEOUT_SECONDS)
                until = datetime.now(timezone.utc) + timedelta(seconds=secs)
                try:
                    await member.timeout(until, reason=reason)
                except discord.HTTPException as exc:
                    logger.warning(
                        "AutoMod timeout failed for %s (%s); falling back to warn+DM.",
                        member.id,
                        exc,
                    )
                    action = "warn"
                    warn_count = len(active_warns) + violation_count
                    extra["Warning Count"] = str(warn_count)
                    extra["Warnings Applied"] = str(violation_count)
                else:
                    case = await self.logging_service.log_action(
                        guild=guild,
                        moderator=bot_user,
                        target=member,
                        action="automod_timeout",
                        reason=reason,
                        duration_seconds=secs,
                        channel=channel,
                        is_automod=True,
                        severity=severity,
                        confidence=confidence,
                        evidence=evidence,
                        extra_fields=extra,
                        notify_target=True,
                        detected_content=detected_summary,
                        warnings_applied=warn_count,
                    )
                    return case

            if action == "warn":
                case = await self.logging_service.log_action(
                    guild=guild,
                    moderator=bot_user,
                    target=member,
                    action="automod_warn",
                    reason=reason,
                    channel=channel,
                    is_automod=True,
                    severity=severity,
                    confidence=confidence,
                    evidence=evidence,
                    extra_fields=extra,
                    notify_target=True,
                    detected_content=detected_summary,
                    warnings_applied=warn_count,
                )
                for idx in range(violation_count):
                    term_note = (
                        f" ({detected_terms[idx]})" if idx < len(detected_terms) else ""
                    )
                    await self.db.add_warning(
                        guild_id=guild.id,
                        user_id=member.id,
                        moderator_id=bot_user.id,
                        moderator_name=str(bot_user),
                        reason=f"{reason}{term_note}",
                        case_id=int(case["guild_case_number"]),
                    )
                return case

            if action == "kick":
                _, dm_status = await self.logging_service.notify_member_with_status(
                    guild=guild,
                    target=member,
                    action="automod_kick",
                    reason=reason,
                    moderator_name=str(bot_user),
                    detected_content=detected_summary,
                    warnings_applied=warn_count,
                )
                extra["DM Status"] = dm_status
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
                    severity=severity,
                    confidence=confidence,
                    evidence=evidence,
                    extra_fields=extra,
                )

            if action == "ban":
                _, dm_status = await self.logging_service.notify_member_with_status(
                    guild=guild,
                    target=member,
                    action="automod_ban",
                    reason=reason,
                    moderator_name=str(bot_user),
                    detected_content=detected_summary,
                    warnings_applied=warn_count,
                )
                extra["DM Status"] = dm_status
                try:
                    await guild.ban(member, reason=reason, delete_message_seconds=86400)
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
                    severity=severity,
                    confidence=confidence,
                    evidence=evidence,
                    extra_fields=extra,
                )

            return None
        finally:
            async with self._lock:
                self._in_flight.discard(key)

    async def process_expired_punishments(self, bot: discord.Client) -> int:
        """Expire due temporary bans, temporary mutes, and automatic raid lockdowns."""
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

        # Expire automatic raid lockdowns
        due_raids = await self.db.get_due_raid_lockdowns()
        for raid in due_raids:
            guild_id = int(raid["guild_id"])
            guild = bot.get_guild(guild_id)
            await self.db.resolve_raid_event(guild_id, resolved_by=bot.user.id if bot.user else None)
            if guild is not None:
                await self.lift_guild_lockdown(guild, "Automatic raid lockdown duration expired.")
                await self.logging_service.send_alert_embed(
                    guild,
                    "raid_alert_channel_id",
                    info_embed(
                        "Raid Lockdown Lifted",
                        "Automatic raid lockdown has expired and server channels were restored.",
                    ),
                )
            processed += 1

        return processed

    @staticmethod
    async def apply_guild_lockdown(guild: discord.Guild, reason: str) -> int:
        """Temporarily restrict @everyone send_messages on text channels during a raid."""
        locked = 0
        for channel in guild.text_channels:
            try:
                overwrite = channel.overwrites_for(guild.default_role)
                if overwrite.send_messages is not False:
                    overwrite.send_messages = False
                    await channel.set_permissions(guild.default_role, overwrite=overwrite, reason=reason)
                    locked += 1
            except discord.HTTPException:
                continue
        return locked

    @staticmethod
    async def lift_guild_lockdown(guild: discord.Guild, reason: str) -> int:
        """Restore @everyone send_messages overwrite on text channels after a raid."""
        unlocked = 0
        for channel in guild.text_channels:
            try:
                overwrite = channel.overwrites_for(guild.default_role)
                if overwrite.send_messages is False:
                    overwrite.send_messages = None
                    await channel.set_permissions(guild.default_role, overwrite=overwrite, reason=reason)
                    unlocked += 1
            except discord.HTTPException:
                continue
        return unlocked
