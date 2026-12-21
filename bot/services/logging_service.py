"""Moderation logging across dedicated channels and member DM notifications."""

from __future__ import annotations

import logging
import traceback
from typing import Any, Optional, Union

import discord

from database import Database
from utils.embeds import case_embed, dm_punishment_embed

logger = logging.getLogger("modbot.logging")


async def send_moderation_dm(
    member: Union[discord.Member, discord.User],
    embed: discord.Embed,
) -> dict[str, Any]:
    """Centralized, reusable asynchronous DM notification function."""
    user_id = getattr(member, "id", None)
    print(f"[DM DEBUG] Starting DM delivery | user_id={user_id} | recipient_type={type(member).__name__}")
    try:
        if not isinstance(member, (discord.Member, discord.User)):
            raise TypeError(f"Invalid Discord member object: {type(member).__name__}")
        if not isinstance(embed, discord.Embed):
            raise TypeError(f"Invalid Discord embed object: {type(embed).__name__}")

        message = await member.send(embed=embed)
        print(
            f"[DM DEBUG] DM delivery completed | user_id={member.id} | "
            f"success=True | message_id={message.id}"
        )
        return {
            "success": True,
            "message_id": message.id,
            "error": None,
        }

    except discord.Forbidden as error:
        logger.warning("DM_FORBIDDEN for user %s: %s", user_id, error)
        print(
            f"[DM DEBUG] DM delivery completed | user_id={user_id} | "
            f"success=False | error=DM_FORBIDDEN ({error})"
        )
        return {
            "success": False,
            "message_id": None,
            "error": "DM_FORBIDDEN",
        }

    except discord.NotFound as error:
        logger.warning("USER_NOT_FOUND for user %s: %s", user_id, error)
        print(
            f"[DM DEBUG] DM delivery completed | user_id={user_id} | "
            f"success=False | error=USER_NOT_FOUND ({error})"
        )
        return {
            "success": False,
            "message_id": None,
            "error": "USER_NOT_FOUND",
        }

    except discord.HTTPException as error:
        logger.warning("DISCORD_HTTP_ERROR for user %s: %s", user_id, error)
        print(
            f"[DM DEBUG] DM delivery completed | user_id={user_id} | "
            f"success=False | error=DISCORD_HTTP_ERROR: {error}"
        )
        return {
            "success": False,
            "message_id": None,
            "error": f"DISCORD_HTTP_ERROR: {error}",
        }

    except Exception as error:
        tb = traceback.format_exc()
        logger.exception("UNEXPECTED_ERROR sending DM to user %s: %s", user_id, error)
        print(
            f"[DM DEBUG] DM delivery completed | user_id={user_id} | "
            f"success=False | error=UNEXPECTED_ERROR: {error}\n{tb}"
        )
        return {
            "success": False,
            "message_id": None,
            "error": f"UNEXPECTED_ERROR: {error}",
        }


class LoggingService:
    """Handles persistent case creation, multi-channel Discord logging, and DMs."""

    def __init__(self, db: Database, bot: Optional[discord.Client] = None) -> None:
        self.db = db
        self.bot = bot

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
        notify_target: bool = False,
        detected_content: Optional[str] = None,
        warnings_applied: Optional[int] = None,
    ) -> dict[str, Any]:
        """Record a moderation case in SQLite, optionally DM the user, and dispatch modlog embed."""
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

        fields = dict(extra_fields or {})
        dm_status: Optional[str] = None
        if notify_target:
            _, dm_status = await self.notify_member_with_status(
                guild=guild,
                target=target,
                action=action,
                reason=reason,
                moderator_name=str(mod_name),
                duration_seconds=duration_seconds,
                case_number=int(case["guild_case_number"]),
                detected_content=detected_content,
                warnings_applied=warnings_applied,
            )
            fields["DM Status"] = dm_status

        act_lower = action.lower()
        if is_automod or act_lower.startswith("automod_"):
            act_category = "automod"
        elif any(k in act_lower for k in ("raid", "lockdown", "security", "impersonation")):
            act_category = "security"
        else:
            act_category = "moderation"

        meta_text = evidence or ""
        if dm_status:
            meta_text = f"{meta_text} | {dm_status}".strip(" |")

        await self.db.record_activity_log(
            guild_id=guild.id,
            category=act_category,
            event_type=action,
            actor_id=moderator.id,
            target_id=target.id,
            channel_id=channel.id if channel else None,
            after_state=f"Case #{case['guild_case_number']} | {reason}",
            evidence_metadata=meta_text or None,
        )

        guild_config = await self.db.ensure_guild_config(guild.id)
        log_channel_id = self._select_log_channel_id(guild_config, action, is_automod)

        if log_channel_id:
            log_channel = guild.get_channel(int(log_channel_id))
            if isinstance(log_channel, discord.TextChannel):
                embed = case_embed(case)
                for name, val in fields.items():
                    embed.add_field(name=name, value=str(val)[:1024], inline=True)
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

    async def _resolve_dm_recipient(
        self,
        guild: discord.Guild,
        target: Union[discord.Member, discord.User, discord.Object],
    ) -> Optional[Union[discord.Member, discord.User]]:
        """Resolve target to a valid discord.Member or discord.User for DM delivery."""
        if isinstance(target, (discord.Member, discord.User)):
            return target

        target_id = getattr(target, "id", None)
        if target_id is None:
            return None

        member = guild.get_member(int(target_id))
        if isinstance(member, discord.Member):
            return member

        try:
            fetched_member = await guild.fetch_member(int(target_id))
            if isinstance(fetched_member, discord.Member):
                return fetched_member
        except discord.HTTPException:
            pass

        if self.bot is not None:
            user = self.bot.get_user(int(target_id))
            if isinstance(user, discord.User):
                return user
            try:
                fetched_user = await self.bot.fetch_user(int(target_id))
                if isinstance(fetched_user, discord.User):
                    return fetched_user
            except discord.HTTPException:
                pass

        return None

    async def notify_member_with_status(
        self,
        guild: discord.Guild,
        target: Union[discord.Member, discord.User, discord.Object],
        action: str,
        reason: str,
        moderator_name: str,
        duration_seconds: Optional[int] = None,
        case_number: Optional[int] = None,
        detected_content: Optional[str] = None,
        warnings_applied: Optional[int] = None,
    ) -> tuple[bool, str]:
        """Attempt DM delivery via centralized send_moderation_dm and return (delivered, status_label)."""
        if getattr(target, "bot", False):
            return False, "DM FAILED — Bot account"

        guild_config = await self.db.ensure_guild_config(guild.id)
        if not guild_config.get("dm_notifications", 1):
            print(
                f"[DM DEBUG] DM skipped | user_id={getattr(target, 'id', None)} | "
                f"guild_id={guild.id} | reason=DISABLED_IN_CONFIG"
            )
            return False, "DM FAILED — Disabled in server config"

        recipient = await self._resolve_dm_recipient(guild, target)
        if recipient is None:
            print(
                f"[DM DEBUG] DM failed | user_id={getattr(target, 'id', None)} | "
                f"guild_id={guild.id} | error=USER_NOT_RESOLVED"
            )
            return False, "DM FAILED — User DMs unavailable"

        if getattr(recipient, "bot", False):
            return False, "DM FAILED — Bot account"

        target_mention = getattr(recipient, "mention", f"<@{recipient.id}>")
        embed = dm_punishment_embed(
            guild_name=guild.name,
            action=action,
            reason=reason,
            moderator_name=moderator_name,
            duration_seconds=duration_seconds,
            case_number=case_number,
            target_mention=target_mention,
            detected_content=detected_content,
            warnings_applied=warnings_applied,
        )
        result = await send_moderation_dm(recipient, embed)
        if result["success"]:
            return True, "DM SENT"

        err = str(result.get("error") or "UNKNOWN_ERROR")
        if err in {"DM_FORBIDDEN", "USER_NOT_FOUND"}:
            return False, "DM FAILED — User DMs unavailable"
        if err.startswith("DISCORD_HTTP_ERROR"):
            return False, "DM FAILED — Discord API error"
        return False, f"DM FAILED — {err}"

    async def notify_member(
        self,
        guild: discord.Guild,
        target: Union[discord.Member, discord.User],
        action: str,
        reason: str,
        moderator_name: str,
        duration_seconds: Optional[int] = None,
        case_number: Optional[int] = None,
        detected_content: Optional[str] = None,
        warnings_applied: Optional[int] = None,
    ) -> bool:
        """Send a DM notification to the target user if enabled and DMs are open."""
        delivered, _ = await self.notify_member_with_status(
            guild=guild,
            target=target,
            action=action,
            reason=reason,
            moderator_name=moderator_name,
            duration_seconds=duration_seconds,
            case_number=case_number,
            detected_content=detected_content,
            warnings_applied=warnings_applied,
        )
        return delivered
