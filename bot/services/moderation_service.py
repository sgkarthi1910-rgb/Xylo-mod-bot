"""Core moderation service encapsulating Discord actions, DB state, and logging."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional, Union

import discord

from database import Database
from services.logging_service import LoggingService
from utils.converters import MAX_TIMEOUT_SECONDS


class ModerationService:
    """Executes moderation actions with duplicate protection, logging, and DMs."""

    def __init__(self, db: Database, logging_service: LoggingService) -> None:
        self.db = db
        self.logging_service = logging_service

    async def ban_user(
        self,
        guild: discord.Guild,
        moderator: discord.Member,
        target: Union[discord.Member, discord.User, discord.Object],
        reason: str,
        delete_seconds: int = 0,
        duration_seconds: Optional[int] = None,
        action_name: str = "ban",
    ) -> dict[str, Any]:
        """Ban or tempban a user, notify via DM, and record case."""
        if isinstance(target, (discord.Member, discord.User)):
            await self.logging_service.notify_member(
                guild=guild,
                target=target,
                action=action_name,
                reason=reason,
                moderator_name=str(moderator),
                duration_seconds=duration_seconds,
            )

        await guild.ban(target, reason=reason, delete_message_seconds=delete_seconds)

        case = await self.logging_service.log_action(
            guild=guild,
            moderator=moderator,
            target=target,
            action=action_name,
            reason=reason,
            duration_seconds=duration_seconds,
            status="active",
        )

        if duration_seconds is not None:
            expires_at = (
                datetime.now(timezone.utc) + timedelta(seconds=duration_seconds)
            ).isoformat()
            await self.db.add_active_punishment(
                guild_id=guild.id,
                user_id=target.id,
                punishment_type="tempban",
                expires_at=expires_at,
                case_id=int(case["guild_case_number"]),
            )

        return case

    async def softban_user(
        self,
        guild: discord.Guild,
        moderator: discord.Member,
        target: Union[discord.Member, discord.User],
        reason: str,
        delete_seconds: int = 604800,
    ) -> dict[str, Any]:
        """Ban then immediately unban to purge recent messages."""
        await self.logging_service.notify_member(
            guild=guild,
            target=target,
            action="softban",
            reason=reason,
            moderator_name=str(moderator),
        )
        await guild.ban(target, reason=f"[Softban] {reason}", delete_message_seconds=delete_seconds)
        await guild.unban(target, reason=f"[Softban Unban] {reason}")

        return await self.logging_service.log_action(
            guild=guild,
            moderator=moderator,
            target=target,
            action="softban",
            reason=reason,
            status="executed",
        )

    async def unban_user(
        self,
        guild: discord.Guild,
        moderator: discord.Member,
        user_id: int,
        reason: str,
    ) -> dict[str, Any]:
        """Unban a user by ID and deactivate any tempban record."""
        target = discord.Object(id=user_id)
        try:
            ban_entry = await guild.fetch_ban(target)
            target_obj: Union[discord.User, discord.Object] = ban_entry.user
        except discord.NotFound:
            raise ValueError(f"User ID `{user_id}` is not currently banned.")

        await guild.unban(target_obj, reason=reason)
        await self.db.deactivate_user_punishment(guild.id, user_id, "tempban")

        return await self.logging_service.log_action(
            guild=guild,
            moderator=moderator,
            target=target_obj,
            action="unban",
            reason=reason,
            status="resolved",
        )

    async def kick_user(
        self,
        guild: discord.Guild,
        moderator: discord.Member,
        target: discord.Member,
        reason: str,
    ) -> dict[str, Any]:
        """Kick a member, notify via DM, and log."""
        await self.logging_service.notify_member(
            guild=guild,
            target=target,
            action="kick",
            reason=reason,
            moderator_name=str(moderator),
        )
        await target.kick(reason=reason)
        return await self.logging_service.log_action(
            guild=guild,
            moderator=moderator,
            target=target,
            action="kick",
            reason=reason,
            status="executed",
        )

    async def timeout_member(
        self,
        guild: discord.Guild,
        moderator: discord.Member,
        target: discord.Member,
        duration_seconds: int,
        reason: str,
        action_name: str = "timeout",
    ) -> dict[str, Any]:
        """Apply a Discord communication timeout to a member."""
        bounded = min(duration_seconds, MAX_TIMEOUT_SECONDS)
        until = datetime.now(timezone.utc) + timedelta(seconds=bounded)
        await target.timeout(until, reason=reason)

        case = await self.logging_service.log_action(
            guild=guild,
            moderator=moderator,
            target=target,
            action=action_name,
            reason=reason,
            duration_seconds=bounded,
            status="active",
        )
        await self.logging_service.notify_member(
            guild=guild,
            target=target,
            action=action_name,
            reason=reason,
            moderator_name=str(moderator),
            duration_seconds=bounded,
            case_number=int(case["guild_case_number"]),
        )
        return case

    async def untimeout_member(
        self,
        guild: discord.Guild,
        moderator: discord.Member,
        target: discord.Member,
        reason: str,
        action_name: str = "untimeout",
    ) -> dict[str, Any]:
        """Remove a Discord timeout (and mute role if present) from a member."""
        if target.is_timed_out():
            await target.timeout(None, reason=reason)

        guild_config = await self.db.ensure_guild_config(guild.id)
        mute_role_id = guild_config.get("mute_role_id")
        if mute_role_id:
            role = guild.get_role(int(mute_role_id))
            if role and role in target.roles:
                await target.remove_roles(role, reason=reason)

        await self.db.deactivate_user_punishment(guild.id, target.id, "tempmute")

        return await self.logging_service.log_action(
            guild=guild,
            moderator=moderator,
            target=target,
            action=action_name,
            reason=reason,
            status="resolved",
        )

    async def mute_member(
        self,
        guild: discord.Guild,
        moderator: discord.Member,
        target: discord.Member,
        reason: str,
        duration_seconds: Optional[int] = None,
    ) -> dict[str, Any]:
        """Mute a member using configured mute role or Discord timeout."""
        guild_config = await self.db.ensure_guild_config(guild.id)
        mute_role_id = guild_config.get("mute_role_id")
        action_name = "tempmute" if duration_seconds is not None else "mute"

        applied_role = False
        if mute_role_id:
            role = guild.get_role(int(mute_role_id))
            if role is not None:
                await target.add_roles(role, reason=reason)
                applied_role = True

        if not applied_role:
            secs = min(duration_seconds or MAX_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS)
            until = datetime.now(timezone.utc) + timedelta(seconds=secs)
            await target.timeout(until, reason=reason)
            if duration_seconds is None:
                duration_seconds = secs

        case = await self.logging_service.log_action(
            guild=guild,
            moderator=moderator,
            target=target,
            action=action_name,
            reason=reason,
            duration_seconds=duration_seconds,
            status="active",
        )

        if duration_seconds is not None:
            expires_at = (
                datetime.now(timezone.utc) + timedelta(seconds=duration_seconds)
            ).isoformat()
            await self.db.add_active_punishment(
                guild_id=guild.id,
                user_id=target.id,
                punishment_type="tempmute",
                expires_at=expires_at,
                case_id=int(case["guild_case_number"]),
            )

        await self.logging_service.notify_member(
            guild=guild,
            target=target,
            action=action_name,
            reason=reason,
            moderator_name=str(moderator),
            duration_seconds=duration_seconds,
            case_number=int(case["guild_case_number"]),
        )
        return case
