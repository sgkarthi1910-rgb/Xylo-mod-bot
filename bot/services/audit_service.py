"""Comprehensive audit logging service with attribution, deduplication, and retry queue."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Optional

import discord

from database import Database

logger = logging.getLogger("modbot.audit")

CATEGORY_COLORS: dict[str, discord.Color] = {
    "messages": discord.Color.blue(),
    "members": discord.Color.teal(),
    "roles": discord.Color.purple(),
    "channels": discord.Color.gold(),
    "server": discord.Color.dark_gold(),
    "voice": discord.Color.light_grey(),
    "moderation": discord.Color.red(),
    "security": discord.Color.dark_red(),
    "automod": discord.Color.orange(),
}


class AuditService:
    """Persists activity logs to SQLite, resolves audit attribution, and queues Discord delivery."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self._dedup_cache: dict[str, float] = {}
        self._recent_audit_entries: deque[tuple[int, int, discord.AuditLogAction, int, Optional[int], float]] = deque(maxlen=250)
        self._delivery_queue: asyncio.Queue[tuple[discord.Guild, dict[str, Any], discord.Embed, int]] = asyncio.Queue(maxsize=1000)

    def is_duplicate(self, dedup_key: Optional[str], ttl_seconds: float = 5.0) -> bool:
        if not dedup_key:
            return False
        now = time.monotonic()
        expired = [k for k, ts in self._dedup_cache.items() if now - ts > ttl_seconds]
        for k in expired:
            self._dedup_cache.pop(k, None)
        if dedup_key in self._dedup_cache:
            return True
        self._dedup_cache[dedup_key] = now
        return False

    def cache_audit_entry(self, guild_id: int, entry: discord.AuditLogEntry) -> None:
        """Cache gateway-delivered audit log entries to minimize REST API calls."""
        target_id = entry.target.id if entry.target and hasattr(entry.target, "id") else None
        actor_id = entry.user.id if entry.user else None
        if actor_id is not None:
            self._recent_audit_entries.append(
                (guild_id, entry.id, entry.action, actor_id, target_id, time.monotonic())
            )

    async def find_audit_actor(
        self,
        guild: discord.Guild,
        action: discord.AuditLogAction,
        target_id: Optional[int] = None,
        max_age_seconds: float = 10.0,
    ) -> tuple[Optional[int], Optional[int]]:
        """Return (actor_id, audit_log_id) if reliably attributable; otherwise (None, None)."""
        now_mono = time.monotonic()
        for g_id, entry_id, act, actor_id, t_id, ts in reversed(self._recent_audit_entries):
            if g_id == guild.id and act == action and (now_mono - ts) <= max_age_seconds:
                if target_id is None or t_id == target_id:
                    return actor_id, entry_id

        if not guild.me or not guild.me.guild_permissions.view_audit_log:
            return None, None

        now_utc = datetime.now(timezone.utc)
        try:
            async for entry in guild.audit_logs(limit=5, action=action):
                age = (now_utc - entry.created_at).total_seconds()
                if age > max_age_seconds:
                    continue
                e_target_id = entry.target.id if entry.target and hasattr(entry.target, "id") else None
                if target_id is not None and e_target_id != target_id:
                    continue
                if entry.user is not None:
                    self.cache_audit_entry(guild.id, entry)
                    return entry.user.id, entry.id
        except discord.HTTPException:
            return None, None
        return None, None

    @staticmethod
    def build_activity_embed(
        guild: discord.Guild,
        category: str,
        event_type: str,
        title: str,
        actor_id: Optional[int] = None,
        target_id: Optional[int] = None,
        channel_id: Optional[int] = None,
        message_id: Optional[int] = None,
        before_state: Optional[str] = None,
        after_state: Optional[str] = None,
        audit_log_id: Optional[int] = None,
        evidence_metadata: Optional[dict[str, Any]] = None,
    ) -> discord.Embed:
        embed = discord.Embed(
            title=title[:256],
            color=CATEGORY_COLORS.get(category, discord.Color.blurple()),
            timestamp=datetime.now(timezone.utc),
        )
        if actor_id is not None:
            embed.add_field(name="Actor", value=f"<@{actor_id}> (`{actor_id}`)", inline=True)
        if target_id is not None:
            embed.add_field(name="Target", value=f"<@{target_id}> (`{target_id}`)", inline=True)
        if channel_id is not None:
            embed.add_field(name="Channel", value=f"<#{channel_id}> (`{channel_id}`)", inline=True)
        if message_id is not None:
            embed.add_field(name="Message ID", value=f"`{message_id}`", inline=True)
        if before_state:
            embed.add_field(name="BEFORE", value=before_state[:1024], inline=False)
        if after_state:
            embed.add_field(name="AFTER", value=after_state[:1024], inline=False)
        if evidence_metadata:
            summary = ", ".join(f"{k}: {v}" for k, v in evidence_metadata.items() if v is not None)
            if summary:
                embed.add_field(name="Evidence", value=summary[:1024], inline=False)
        footer_parts = [f"Category: {category}", f"Event: {event_type}"]
        if audit_log_id:
            footer_parts.append(f"Audit ID: {audit_log_id}")
        embed.set_footer(text=" | ".join(footer_parts))
        return embed

    async def record_and_dispatch(
        self,
        guild: discord.Guild,
        category: str,
        event_type: str,
        title: str,
        actor_id: Optional[int] = None,
        target_id: Optional[int] = None,
        channel_id: Optional[int] = None,
        message_id: Optional[int] = None,
        before_state: Optional[str] = None,
        after_state: Optional[str] = None,
        audit_log_id: Optional[int] = None,
        evidence_metadata: Optional[dict[str, Any]] = None,
        dedup_key: Optional[str] = None,
        dispatch_to_discord: bool = True,
    ) -> Optional[dict[str, Any]]:
        """Persist an activity log to SQLite immediately and queue Discord delivery."""
        if self.is_duplicate(dedup_key):
            return None

        evidence_json = json.dumps(evidence_metadata) if evidence_metadata else None
        row = await self.db.record_activity_log(
            guild_id=guild.id,
            category=category,
            event_type=event_type,
            actor_id=actor_id,
            target_id=target_id,
            channel_id=channel_id,
            message_id=message_id,
            before_state=before_state,
            after_state=after_state,
            audit_log_id=audit_log_id,
            evidence_metadata=evidence_json,
            dedup_key=dedup_key,
        )

        if dispatch_to_discord:
            embed = self.build_activity_embed(
                guild=guild,
                category=category,
                event_type=event_type,
                title=title,
                actor_id=actor_id,
                target_id=target_id,
                channel_id=channel_id,
                message_id=message_id,
                before_state=before_state,
                after_state=after_state,
                audit_log_id=audit_log_id,
                evidence_metadata=evidence_metadata,
            )
            try:
                self._delivery_queue.put_nowait((guild, row, embed, 0))
            except asyncio.QueueFull:
                logger.warning("Audit delivery queue full; log %s persisted in SQLite.", row["log_id"])

        return row

    async def process_delivery_queue(self, max_batch: int = 15) -> int:
        """Deliver queued audit embeds with retry on transient Discord API errors."""
        delivered_count = 0
        requeue: list[tuple[discord.Guild, dict[str, Any], discord.Embed, int]] = []

        for _ in range(max_batch):
            try:
                guild, row, embed, attempts = self._delivery_queue.get_nowait()
            except asyncio.QueueEmpty:
                break

            guild_cfg = await self.db.ensure_guild_config(guild.id)
            channel_id = guild_cfg.get("mod_log_channel_id")
            if not channel_id:
                continue

            channel = guild.get_channel(int(channel_id))
            if not isinstance(channel, discord.TextChannel):
                continue

            try:
                await channel.send(embed=embed)
                await self.db.mark_activity_delivered(int(row["log_id"]))
                delivered_count += 1
            except discord.Forbidden:
                continue
            except discord.HTTPException as exc:
                if attempts < 3:
                    requeue.append((guild, row, embed, attempts + 1))
                else:
                    logger.warning("Dropping Discord delivery for log %s after 3 retries: %s", row["log_id"], exc)

        for item in requeue:
            try:
                self._delivery_queue.put_nowait(item)
            except asyncio.QueueFull:
                break

        return delivered_count
