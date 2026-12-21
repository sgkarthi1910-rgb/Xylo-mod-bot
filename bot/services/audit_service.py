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
    "invites": discord.Color.green(),
    "moderation": discord.Color.red(),
    "security": discord.Color.dark_red(),
    "automod": discord.Color.orange(),
}

DEFAULT_LOG_CATEGORIES: dict[str, bool] = {
    "messages": True,
    "members": True,
    "roles": True,
    "channels": True,
    "server": True,
    "voice": True,
    "invites": True,
    "moderation": True,
    "security": True,
    "automod": True,
}

SEVERITY_BADGES: dict[str, str] = {
    "low": "🟢 LOW",
    "medium": "🟡 MEDIUM",
    "high": "🟠 HIGH",
    "critical": "🔴 CRITICAL",
}


class AuditService:
    """Persists activity logs to SQLite, resolves audit attribution, and queues Discord delivery."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self._dedup_cache: dict[str, float] = {}
        self._recent_audit_entries: deque[
            tuple[int, int, discord.AuditLogAction, int, Optional[int], Optional[str], float]
        ] = deque(maxlen=300)
        self._delivery_queue: asyncio.Queue[
            tuple[discord.Guild, dict[str, Any], list[discord.Embed], int]
        ] = asyncio.Queue(maxsize=1000)

    @staticmethod
    def parse_category_config(raw: Optional[str]) -> dict[str, bool]:
        config = dict(DEFAULT_LOG_CATEGORIES)
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    for k, v in parsed.items():
                        if k in config:
                            config[k] = bool(v)
            except (json.JSONDecodeError, TypeError):
                pass
        return config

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
        reason = getattr(entry, "reason", None)
        if actor_id is not None:
            self._recent_audit_entries.append(
                (guild_id, entry.id, entry.action, actor_id, target_id, reason, time.monotonic())
            )

    def _lookup_cached_audit(
        self,
        guild_id: int,
        action: discord.AuditLogAction,
        target_id: Optional[int],
        max_age_seconds: float,
    ) -> tuple[Optional[int], Optional[int], Optional[str]]:
        now_mono = time.monotonic()
        for g_id, entry_id, act, actor_id, t_id, reason, ts in reversed(self._recent_audit_entries):
            if g_id == guild_id and act == action and (now_mono - ts) <= max_age_seconds:
                if target_id is None or t_id == target_id:
                    return actor_id, entry_id, reason
        return None, None, None

    async def find_audit_details(
        self,
        guild: discord.Guild,
        action: discord.AuditLogAction,
        target_id: Optional[int] = None,
        max_age_seconds: float = 10.0,
        wait_for_delay: bool = False,
    ) -> tuple[Optional[int], Optional[int], Optional[str]]:
        """Return (actor_id, audit_log_id, reason) if reliably attributable; otherwise (None, None, None)."""
        actor_id, entry_id, reason = self._lookup_cached_audit(
            guild.id, action, target_id, max_age_seconds
        )
        if actor_id is not None:
            return actor_id, entry_id, reason

        if wait_for_delay:
            await asyncio.sleep(0.35)
            actor_id, entry_id, reason = self._lookup_cached_audit(
                guild.id, action, target_id, max_age_seconds
            )
            if actor_id is not None:
                return actor_id, entry_id, reason

        if not guild.me or not guild.me.guild_permissions.view_audit_log:
            return None, None, None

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
                    return entry.user.id, entry.id, getattr(entry, "reason", None)
        except discord.HTTPException:
            return None, None, None
        return None, None, None

    async def find_audit_actor(
        self,
        guild: discord.Guild,
        action: discord.AuditLogAction,
        target_id: Optional[int] = None,
        max_age_seconds: float = 10.0,
        wait_for_delay: bool = False,
    ) -> tuple[Optional[int], Optional[int]]:
        """Return (actor_id, audit_log_id) if reliably attributable; otherwise (None, None)."""
        actor_id, entry_id, _ = await self.find_audit_details(
            guild, action, target_id=target_id, max_age_seconds=max_age_seconds, wait_for_delay=wait_for_delay
        )
        return actor_id, entry_id

    @staticmethod
    def _split_chunks(text: str, chunk_size: int = 1000, max_chunks: int = 3) -> list[str]:
        if len(text) <= chunk_size:
            return [text]
        chunks: list[str] = []
        for i in range(0, len(text), chunk_size):
            if len(chunks) >= max_chunks:
                chunks[-1] = chunks[-1][: chunk_size - 45] + "\n...[truncated; see DB log]"
                break
            chunks.append(text[i : i + chunk_size])
        return chunks

    @classmethod
    def build_activity_embeds(
        cls,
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
        severity: str = "low",
        log_id: Optional[int] = None,
        show_unknown_actor: bool = False,
    ) -> list[discord.Embed]:
        badge = SEVERITY_BADGES.get(severity.lower(), "🟢 LOW")
        color = CATEGORY_COLORS.get(category, discord.Color.blurple())
        now = datetime.now(timezone.utc)

        embed = discord.Embed(
            title=title[:256],
            color=color,
            timestamp=now,
        )
        embed.add_field(name="Category", value=f"`{category.upper()}`", inline=True)
        embed.add_field(name="Severity", value=badge, inline=True)

        if actor_id is not None:
            embed.add_field(name="Responsible / Actor", value=f"<@{actor_id}> (`{actor_id}`)", inline=True)
        elif show_unknown_actor:
            embed.add_field(name="Responsible / Actor", value="Unknown (not exposed in Audit Log)", inline=True)

        if target_id is not None:
            embed.add_field(name="Target User", value=f"<@{target_id}> (`{target_id}`)", inline=True)
        if channel_id is not None:
            embed.add_field(name="Channel", value=f"<#{channel_id}> (`{channel_id}`)", inline=True)
        if message_id is not None:
            msg_val = f"`{message_id}`"
            if channel_id is not None:
                msg_val += f" ([Jump](https://discord.com/channels/{guild.id}/{channel_id}/{message_id}))"
            embed.add_field(name="Message ID", value=msg_val, inline=True)

        extra_embeds: list[discord.Embed] = []

        if before_state:
            chunks = cls._split_chunks(before_state, 1000, max_chunks=2)
            embed.add_field(name="BEFORE", value=chunks[0], inline=False)
            for idx, extra in enumerate(chunks[1:], start=2):
                cont = discord.Embed(title=f"{title[:200]} (Before cont. {idx})", color=color, timestamp=now)
                cont.add_field(name="BEFORE (cont.)", value=extra, inline=False)
                extra_embeds.append(cont)

        if after_state:
            chunks = cls._split_chunks(after_state, 1000, max_chunks=2)
            embed.add_field(name="AFTER", value=chunks[0], inline=False)
            for idx, extra in enumerate(chunks[1:], start=2):
                cont = discord.Embed(title=f"{title[:200]} (After cont. {idx})", color=color, timestamp=now)
                cont.add_field(name="AFTER (cont.)", value=extra, inline=False)
                extra_embeds.append(cont)

        if evidence_metadata:
            lines = [f"**{k}:** {v}" for k, v in evidence_metadata.items() if v is not None]
            summary = "\n".join(lines)
            if summary:
                embed.add_field(name="Details", value=summary[:1024], inline=False)

        footer_parts = [f"Event: {event_type}"]
        if log_id is not None:
            footer_parts.append(f"Log #{log_id}")
        if audit_log_id:
            footer_parts.append(f"Audit ID: {audit_log_id}")
        embed.set_footer(text=" | ".join(footer_parts))
        return [embed, *extra_embeds]

    @classmethod
    def build_activity_embed(
        cls,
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
        return cls.build_activity_embeds(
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
        )[0]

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
        severity: str = "low",
        show_unknown_actor: bool = False,
    ) -> Optional[dict[str, Any]]:
        """Persist an activity log to SQLite immediately and queue Discord delivery."""
        guild_cfg = await self.db.ensure_guild_config(guild.id)
        cat_cfg = self.parse_category_config(guild_cfg.get("log_categories_config"))
        if not cat_cfg.get(category, True):
            return None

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
            embeds = self.build_activity_embeds(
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
                severity=severity,
                log_id=int(row["log_id"]),
                show_unknown_actor=show_unknown_actor,
            )
            try:
                self._delivery_queue.put_nowait((guild, row, embeds, 0))
            except asyncio.QueueFull:
                logger.warning("Audit delivery queue full; log %s persisted in SQLite.", row["log_id"])

        return row

    async def process_delivery_queue(self, max_batch: int = 10) -> int:
        """Deliver queued audit embeds with rate-limit handling and retry on transient Discord API errors."""
        delivered_count = 0
        requeue: list[tuple[discord.Guild, dict[str, Any], list[discord.Embed], int]] = []

        for _ in range(max_batch):
            try:
                guild, row, embeds, attempts = self._delivery_queue.get_nowait()
            except asyncio.QueueEmpty:
                break

            guild_cfg = await self.db.ensure_guild_config(guild.id)
            channel_id = guild_cfg.get("mod_log_channel_id")
            if not channel_id:
                continue

            channel = guild.get_channel(int(channel_id))
            if not isinstance(channel, (discord.TextChannel, discord.Thread)):
                logger.warning(
                    "Configured mod_log_channel_id %s in guild %s is missing or not a text channel/thread.",
                    channel_id,
                    guild.id,
                )
                continue

            try:
                if row.get("event_type") == "message_edit" and row.get("message_id"):
                    msg_id = int(row["message_id"])
                    snap = await self.db.get_message_snapshot(msg_id)
                    existing_log_id = (
                        int(snap["edit_log_message_id"])
                        if snap and snap.get("edit_log_message_id") and int(snap.get("edit_log_channel_id") or 0) == int(channel_id)
                        else None
                    )
                    edited_existing = False
                    if existing_log_id is not None:
                        try:
                            existing_msg = await channel.fetch_message(existing_log_id)
                            await existing_msg.edit(embed=embeds[0])
                            edited_existing = True
                        except discord.NotFound:
                            edited_existing = False

                    if not edited_existing:
                        sent_msg = None
                        for emb in embeds:
                            sent_msg = await channel.send(embed=emb)
                        if sent_msg is not None and snap is not None:
                            await self.db.set_snapshot_edit_log(
                                msg_id,
                                int(channel_id),
                                sent_msg.id,
                                max(1, int(snap.get("edit_count") or 1)),
                            )
                else:
                    for emb in embeds:
                        await channel.send(embed=emb)
                await self.db.mark_activity_delivered(int(row["log_id"]))
                delivered_count += 1
            except discord.Forbidden:
                logger.warning(
                    "Missing permissions to send activity log %s to channel %s in guild %s.",
                    row["log_id"],
                    channel_id,
                    guild.id,
                )
                continue
            except discord.HTTPException as exc:
                if exc.status == 429:
                    retry_after = getattr(exc, "retry_after", 1.5) or 1.5
                    await asyncio.sleep(min(float(retry_after), 5.0))
                if attempts < 3:
                    requeue.append((guild, row, embeds, attempts + 1))
                else:
                    logger.warning(
                        "Dropping Discord delivery for log %s after 3 retries: %s",
                        row["log_id"],
                        exc,
                    )

        for item in requeue:
            try:
                self._delivery_queue.put_nowait(item)
            except asyncio.QueueFull:
                break

        return delivered_count
