"""Comprehensive Discord Gateway audit event listeners."""

from __future__ import annotations

import difflib
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import discord
from discord.ext import commands, tasks

logger = logging.getLogger("modbot.audit_cog")

URL_PATTERN = re.compile(r"https?://[^\s<>]+", re.IGNORECASE)
DANGEROUS_PERMISSIONS = {
    "administrator",
    "manage_guild",
    "manage_roles",
    "manage_channels",
    "manage_webhooks",
    "ban_members",
    "kick_members",
    "mention_everyone",
    "manage_messages",
    "moderate_members",
}


class AuditCog(commands.Cog, name="Audit Logging"):
    """Captures all observable server events and stores them permanently in SQLite."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.delivery_loop.start()
        self.retention_loop.start()

    async def cog_unload(self) -> None:
        self.delivery_loop.cancel()
        self.retention_loop.cancel()

    @tasks.loop(seconds=3)
    async def delivery_loop(self) -> None:
        try:
            await self.bot.audit_service.process_delivery_queue()
        except Exception as exc:
            logger.debug("Audit delivery loop error: %s", exc)

    @delivery_loop.before_loop
    async def before_delivery(self) -> None:
        await self.bot.wait_until_ready()

    @tasks.loop(hours=12)
    async def retention_loop(self) -> None:
        try:
            for guild in self.bot.guilds:
                cfg = await self.bot.db.ensure_guild_config(guild.id)
                days = int(cfg.get("log_retention_days", 90))
                if days > 0:
                    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
                    await self.bot.db.apply_log_retention(guild.id, cutoff)
        except Exception as exc:
            logger.debug("Retention loop error: %s", exc)

    @retention_loop.before_loop
    async def before_retention(self) -> None:
        await self.bot.wait_until_ready()

    # ------------------------------------------------------------------
    # Native Audit Log Attribution
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_audit_log_entry_create(self, entry: discord.AuditLogEntry) -> None:
        self.bot.audit_service.cache_audit_entry(entry.guild.id, entry)

    # ------------------------------------------------------------------
    # 1. Message Activity Logs
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or message.author.bot:
            return

        attachments_meta = [
            {"filename": a.filename, "url": a.url} for a in getattr(message, "attachments", [])
        ]
        reply_to_id = (
            message.reference.message_id
            if getattr(message, "reference", None) and message.reference.message_id
            else None
        )
        try:
            await self.bot.db.upsert_message_snapshot(
                message_id=message.id,
                guild_id=message.guild.id,
                channel_id=message.channel.id,
                author_id=message.author.id,
                author_name=str(message.author),
                content=message.content or "",
                attachments=attachments_meta,
                embeds_count=len(getattr(message, "embeds", [])),
                reply_to_id=reply_to_id,
                created_at=message.created_at.isoformat() if message.created_at else None,
            )
        except Exception as exc:
            logger.debug("Failed to persist message snapshot %s: %s", message.id, exc)

    @staticmethod
    def _describe_text_diff(before_text: str, after_text: str) -> list[str]:
        if before_text == after_text:
            return []
        b_words = before_text.split()
        a_words = after_text.split()
        sm = difflib.SequenceMatcher(None, b_words, a_words)
        added: list[str] = []
        removed: list[str] = []
        replaced: list[str] = []
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag == "insert":
                added.append(" ".join(a_words[j1:j2]))
            elif tag == "delete":
                removed.append(" ".join(b_words[i1:i2]))
            elif tag == "replace":
                replaced.append(f"`{' '.join(b_words[i1:i2])}` → `{' '.join(a_words[j1:j2])}`")
        parts: list[str] = []
        if added:
            parts.append(f"Text added: {', '.join(added)[:200]}")
        if removed:
            parts.append(f"Text removed: {', '.join(removed)[:200]}")
        if replaced:
            parts.append(f"Text replaced: {', '.join(replaced)[:250]}")
        return parts or ["Text content modified"]

    async def _process_message_edit(
        self,
        guild: discord.Guild,
        channel_id: int,
        channel_name: str,
        message_id: int,
        author_id: Optional[int],
        author_label: str,
        before_content: Optional[str],
        after_content: str,
        before_atts: list[tuple[str, str]],
        after_atts: list[tuple[str, str]],
        before_embeds: int,
        after_embeds: int,
        before_flags: int,
        after_flags: int,
        before_pinned: Optional[bool],
        after_pinned: Optional[bool],
        edit_ts: str,
        reply_to_id: Optional[int] = None,
        created_ts: Optional[str] = None,
    ) -> None:
        snap = await self.bot.db.get_message_snapshot(message_id)
        if before_content is None and snap is not None:
            before_content = snap.get("content") or ""
        original_content = (
            (snap.get("original_content") if snap and snap.get("original_content") is not None else before_content)
            or ""
        )
        prev_content = before_content if before_content is not None else original_content

        content_changed = prev_content != after_content
        pin_changed = before_pinned is not None and after_pinned is not None and before_pinned != after_pinned
        att_changed = before_atts != after_atts
        embed_changed = before_embeds != after_embeds
        flags_changed = before_flags != after_flags

        if not (content_changed or pin_changed or att_changed or embed_changed or flags_changed):
            return

        new_edit_count = (int(snap.get("edit_count") or 0) + 1) if snap else 1
        try:
            await self.bot.db.upsert_message_snapshot(
                message_id=message_id,
                guild_id=guild.id,
                channel_id=channel_id,
                author_id=author_id or 0,
                author_name=author_label,
                content=after_content,
                attachments=[{"filename": fn, "url": u} for fn, u in after_atts],
                embeds_count=after_embeds,
                reply_to_id=reply_to_id,
                created_at=created_ts,
                original_content=original_content,
            )
            if snap and snap.get("edit_log_message_id") and snap.get("edit_log_channel_id"):
                await self.bot.db.set_snapshot_edit_log(
                    message_id,
                    int(snap["edit_log_channel_id"]),
                    int(snap["edit_log_message_id"]),
                    new_edit_count,
                )
        except Exception as exc:
            logger.debug("Failed to update message snapshot %s: %s", message_id, exc)

        if pin_changed:
            ev = "message_pin" if after_pinned else "message_unpin"
            await self.bot.audit_service.record_and_dispatch(
                guild=guild,
                category="messages",
                event_type=ev,
                title=f"Message {'Pinned' if after_pinned else 'Unpinned'}",
                actor_id=author_id,
                channel_id=channel_id,
                message_id=message_id,
                after_state=(after_content or "*[No text]*")[:1000],
                dedup_key=f"{ev}:{message_id}:{after_pinned}",
            )
            if not (content_changed or att_changed or embed_changed or flags_changed):
                return

        changes: list[str] = []
        if content_changed:
            changes.extend(self._describe_text_diff(prev_content, after_content))
        if att_changed:
            added_a = [fn for fn, _ in after_atts if (fn, _) not in before_atts]
            removed_a = [fn for fn, _ in before_atts if (fn, _) not in after_atts]
            if added_a:
                changes.append(f"Attachments added: {', '.join(added_a)}")
            if removed_a:
                changes.append(f"Attachments removed: {', '.join(removed_a)}")
        if embed_changed:
            changes.append(f"Embeds: {before_embeds} → {after_embeds}")
        before_links = set(URL_PATTERN.findall(prev_content))
        after_links = set(URL_PATTERN.findall(after_content))
        added_links = after_links - before_links
        removed_links = before_links - after_links
        if added_links:
            changes.append(f"Links added: {', '.join(sorted(added_links)[:3])}")
        if removed_links:
            changes.append(f"Links removed: {', '.join(sorted(removed_links)[:3])}")
        if flags_changed:
            changes.append(f"Flags: {before_flags} → {after_flags}")

        await self.bot.audit_service.record_and_dispatch(
            guild=guild,
            category="messages",
            event_type="message_edit",
            title="Message Edited",
            actor_id=author_id,
            channel_id=channel_id,
            message_id=message_id,
            before_state=original_content or "*[Unavailable / Empty]*",
            after_state=after_content or "*[Empty]*",
            evidence_metadata={
                "CHANGES": "; ".join(changes) or "Metadata updated",
                "AUTHOR": f"{author_label} ({author_id})" if author_id else author_label,
                "CHANNEL": f"#{channel_name}",
                "MESSAGE ID": f"`{message_id}`",
                "EDITS": str(new_edit_count) if new_edit_count > 1 else None,
                "TIME": edit_ts,
            },
            dedup_key=f"edit:{message_id}:{edit_ts}",
        )

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message) -> None:
        if before.guild is None or before.author.bot:
            return
        edit_ts = (after.edited_at or datetime.now(timezone.utc)).isoformat()
        await self._process_message_edit(
            guild=before.guild,
            channel_id=before.channel.id,
            channel_name=str(getattr(before.channel, "name", before.channel.id)),
            message_id=before.id,
            author_id=before.author.id,
            author_label=str(before.author),
            before_content=before.content or "",
            after_content=after.content or "",
            before_atts=[(a.filename, a.url) for a in getattr(before, "attachments", [])],
            after_atts=[(a.filename, a.url) for a in getattr(after, "attachments", [])],
            before_embeds=len(getattr(before, "embeds", [])),
            after_embeds=len(getattr(after, "embeds", [])),
            before_flags=getattr(getattr(before, "flags", None), "value", 0),
            after_flags=getattr(getattr(after, "flags", None), "value", 0),
            before_pinned=before.pinned,
            after_pinned=after.pinned,
            edit_ts=edit_ts,
            reply_to_id=(
                after.reference.message_id
                if getattr(after, "reference", None) and after.reference.message_id
                else None
            ),
            created_ts=after.created_at.isoformat() if after.created_at else None,
        )

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent) -> None:
        if payload.guild_id is None or payload.cached_message is not None:
            return
        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return
        data = payload.data or {}
        author_data = data.get("author") or {}
        if author_data.get("bot"):
            return
        if "content" not in data and "embeds" not in data and "attachments" not in data:
            return
        ch = guild.get_channel(payload.channel_id)
        ch_name = getattr(ch, "name", str(payload.channel_id))
        author_id = int(author_data["id"]) if author_data.get("id") else None
        author_label = author_data.get("username") or "Unknown"
        after_atts = [(a.get("filename", "?"), a.get("url", "")) for a in data.get("attachments") or []]
        edit_ts = data.get("edited_timestamp") or datetime.now(timezone.utc).isoformat()
        await self._process_message_edit(
            guild=guild,
            channel_id=payload.channel_id,
            channel_name=ch_name,
            message_id=payload.message_id,
            author_id=author_id,
            author_label=author_label,
            before_content=None,
            after_content=data.get("content") or "",
            before_atts=[],
            after_atts=after_atts,
            before_embeds=0,
            after_embeds=len(data.get("embeds") or []),
            before_flags=0,
            after_flags=int(data.get("flags") or 0),
            before_pinned=None,
            after_pinned=data.get("pinned"),
            edit_ts=edit_ts,
        )

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        if payload.guild_id is None:
            return
        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return

        cached = payload.cached_message
        if cached is not None and cached.author.bot:
            return

        snapshot = None
        if cached is None:
            snapshot = await self.bot.db.get_message_snapshot(payload.message_id)

        target_author_id = (
            cached.author.id if cached else (int(snapshot["author_id"]) if snapshot else None)
        )
        actor_id, audit_id, reason = await self.bot.audit_service.find_audit_details(
            guild,
            discord.AuditLogAction.message_delete,
            target_id=target_author_id,
            wait_for_delay=True,
        )

        if cached is not None:
            attachments = [f"{a.filename} ({a.url})" for a in cached.attachments]
            embeds_cnt = len(cached.embeds)
            before_text = cached.content or "*[No text content]*"
            created_ts = cached.created_at.isoformat() if cached.created_at else None
            reply_id = (
                cached.reference.message_id
                if getattr(cached, "reference", None) and cached.reference.message_id
                else None
            )
            source = "gateway_cache"
        elif snapshot is not None:
            try:
                att_list = json.loads(snapshot.get("attachments") or "[]")
            except (json.JSONDecodeError, TypeError):
                att_list = []
            attachments = [f"{a.get('filename', '?')} ({a.get('url', '')})" for a in att_list]
            embeds_cnt = int(snapshot.get("embeds_count") or 0)
            before_text = snapshot.get("content") or "*[No text content]*"
            created_ts = snapshot.get("created_at")
            reply_id = snapshot.get("reply_to_id")
            source = "persistent_snapshot"
        else:
            attachments = []
            embeds_cnt = 0
            before_text = "*[Content unavailable — message predates snapshot cache]*"
            created_ts = None
            reply_id = None
            source = "unavailable"

        await self.bot.audit_service.record_and_dispatch(
            guild=guild,
            category="messages",
            event_type="message_delete",
            title="Message Deleted",
            actor_id=actor_id,
            target_id=target_author_id,
            channel_id=payload.channel_id,
            message_id=payload.message_id,
            before_state=before_text,
            audit_log_id=audit_id,
            evidence_metadata={
                "attachments": ", ".join(attachments) if attachments else None,
                "embeds": embeds_cnt if embeds_cnt else None,
                "reply_to": f"`{reply_id}`" if reply_id else None,
                "created_at": created_ts,
                "cache_source": source,
                "reason": reason,
            },
            dedup_key=f"del:{payload.message_id}",
            severity="medium",
            show_unknown_actor=True,
        )

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent) -> None:
        if payload.guild_id is None:
            return
        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return

        actor_id, audit_id, reason = await self.bot.audit_service.find_audit_details(
            guild, discord.AuditLogAction.message_bulk_delete, wait_for_delay=True
        )
        snapshots = await self.bot.db.get_message_snapshots(list(payload.message_ids))
        cached_map = {m.id: m for m in payload.cached_messages}
        sample_lines: list[str] = []
        for mid in list(payload.message_ids)[:5]:
            if mid in cached_map:
                m = cached_map[mid]
                sample_lines.append(f"• `{mid}` <@{m.author.id}>: {(m.content or '[no text]')[:80]}")
            elif mid in snapshots:
                s = snapshots[mid]
                sample_lines.append(f"• `{mid}` <@{s['author_id']}>: {(s['content'] or '[no text]')[:80]}")

        summary = (
            f"Deleted {len(payload.message_ids)} message(s) "
            f"({len(payload.cached_messages)} in RAM cache, {len(snapshots)} in DB snapshots)."
        )
        if sample_lines:
            summary += "\n" + "\n".join(sample_lines)

        await self.bot.audit_service.record_and_dispatch(
            guild=guild,
            category="messages",
            event_type="bulk_message_delete",
            title="Bulk Messages Deleted",
            actor_id=actor_id,
            channel_id=payload.channel_id,
            before_state=summary,
            audit_log_id=audit_id,
            evidence_metadata={"count": len(payload.message_ids), "reason": reason},
            dedup_key=f"bulkdel:{payload.channel_id}:{len(payload.message_ids)}",
            severity="high",
            show_unknown_actor=True,
        )

    @commands.Cog.listener()
    async def on_guild_channel_pins_update(
        self, channel: discord.abc.GuildChannel, last_pin: Optional[datetime]
    ) -> None:
        actor_id, audit_id = await self.bot.audit_service.find_audit_actor(
            channel.guild, discord.AuditLogAction.message_pin
        )
        await self.bot.audit_service.record_and_dispatch(
            guild=channel.guild,
            category="messages",
            event_type="channel_pins_update",
            title="Channel Pins Updated",
            actor_id=actor_id,
            channel_id=channel.id,
            after_state=f"Last pin timestamp: {last_pin.isoformat() if last_pin else 'Unpinned'}",
            audit_log_id=audit_id,
        )

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        if payload.guild_id is None or (payload.member and payload.member.bot):
            return
        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return
        await self.bot.audit_service.record_and_dispatch(
            guild=guild,
            category="messages",
            event_type="reaction_add",
            title="Reaction Added",
            actor_id=payload.user_id,
            channel_id=payload.channel_id,
            message_id=payload.message_id,
            after_state=str(payload.emoji),
            dedup_key=f"react_add:{payload.message_id}:{payload.user_id}:{payload.emoji}",
            dispatch_to_discord=False,
        )

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent) -> None:
        if payload.guild_id is None:
            return
        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return
        await self.bot.audit_service.record_and_dispatch(
            guild=guild,
            category="messages",
            event_type="reaction_remove",
            title="Reaction Removed",
            actor_id=payload.user_id,
            channel_id=payload.channel_id,
            message_id=payload.message_id,
            before_state=str(payload.emoji),
            dedup_key=f"react_rem:{payload.message_id}:{payload.user_id}:{payload.emoji}",
            dispatch_to_discord=False,
        )

    @commands.Cog.listener()
    async def on_raw_poll_vote_add(self, payload: Any) -> None:
        guild_id = getattr(payload, "guild_id", None)
        if not guild_id:
            return
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            return
        await self.bot.audit_service.record_and_dispatch(
            guild=guild,
            category="messages",
            event_type="poll_vote_add",
            title="Poll Vote Added",
            actor_id=getattr(payload, "user_id", None),
            channel_id=getattr(payload, "channel_id", None),
            message_id=getattr(payload, "message_id", None),
            after_state=f"Answer ID: {getattr(payload, 'answer_id', '?')}",
            dispatch_to_discord=False,
        )

    @commands.Cog.listener()
    async def on_raw_poll_vote_remove(self, payload: Any) -> None:
        guild_id = getattr(payload, "guild_id", None)
        if not guild_id:
            return
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            return
        await self.bot.audit_service.record_and_dispatch(
            guild=guild,
            category="messages",
            event_type="poll_vote_remove",
            title="Poll Vote Removed",
            actor_id=getattr(payload, "user_id", None),
            channel_id=getattr(payload, "channel_id", None),
            message_id=getattr(payload, "message_id", None),
            before_state=f"Answer ID: {getattr(payload, 'answer_id', '?')}",
            dispatch_to_discord=False,
        )

    # ------------------------------------------------------------------
    # 2. Member Activity Logs
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        await self.bot.audit_service.record_and_dispatch(
            guild=member.guild,
            category="members",
            event_type="member_join",
            title="Member Joined",
            target_id=member.id,
            after_state=f"Account created: {member.created_at.isoformat()}",
            evidence_metadata={"bot": member.bot},
            dedup_key=f"join:{member.guild.id}:{member.id}",
        )

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        actor_id, audit_id, reason = await self.bot.audit_service.find_audit_details(
            member.guild, discord.AuditLogAction.kick, target_id=member.id, wait_for_delay=True
        )
        is_kick = actor_id is not None
        await self.bot.audit_service.record_and_dispatch(
            guild=member.guild,
            category="moderation" if is_kick else "members",
            event_type="member_kick" if is_kick else "member_leave",
            title="Member Kicked" if is_kick else "Member Left",
            actor_id=actor_id,
            target_id=member.id,
            before_state=f"Roles: {', '.join(r.name for r in member.roles if not r.is_default()) or 'None'}",
            audit_log_id=audit_id,
            evidence_metadata={"reason": reason} if reason else None,
            dedup_key=f"leave:{member.guild.id}:{member.id}",
            severity="high" if is_kick else "low",
        )

    @commands.Cog.listener()
    async def on_member_ban(self, guild: discord.Guild, user: discord.User) -> None:
        actor_id, audit_id = await self.bot.audit_service.find_audit_actor(
            guild, discord.AuditLogAction.ban, target_id=user.id
        )
        await self.bot.audit_service.record_and_dispatch(
            guild=guild,
            category="moderation",
            event_type="member_ban",
            title="Member Banned",
            actor_id=actor_id,
            target_id=user.id,
            audit_log_id=audit_id,
            dedup_key=f"ban:{guild.id}:{user.id}",
        )

    @commands.Cog.listener()
    async def on_member_unban(self, guild: discord.Guild, user: discord.User) -> None:
        actor_id, audit_id = await self.bot.audit_service.find_audit_actor(
            guild, discord.AuditLogAction.unban, target_id=user.id
        )
        await self.bot.audit_service.record_and_dispatch(
            guild=guild,
            category="moderation",
            event_type="member_unban",
            title="Member Unbanned",
            actor_id=actor_id,
            target_id=user.id,
            audit_log_id=audit_id,
            dedup_key=f"unban:{guild.id}:{user.id}",
        )

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        guild = after.guild

        if before.nick != after.nick:
            actor_id, audit_id = await self.bot.audit_service.find_audit_actor(
                guild, discord.AuditLogAction.member_update, target_id=after.id
            )
            await self.bot.audit_service.record_and_dispatch(
                guild=guild,
                category="members",
                event_type="nickname_change",
                title="Nickname Changed",
                actor_id=actor_id,
                target_id=after.id,
                before_state=before.nick or before.name,
                after_state=after.nick or after.name,
                audit_log_id=audit_id,
            )

        if before.roles != after.roles:
            added = [r for r in after.roles if r not in before.roles]
            removed = [r for r in before.roles if r not in after.roles]
            actor_id, audit_id = await self.bot.audit_service.find_audit_actor(
                guild, discord.AuditLogAction.member_role_update, target_id=after.id
            )
            if added:
                await self.bot.audit_service.record_and_dispatch(
                    guild=guild,
                    category="roles",
                    event_type="member_role_add",
                    title="Member Role Assigned",
                    actor_id=actor_id,
                    target_id=after.id,
                    after_state=", ".join(f"@{r.name} ({r.id})" for r in added),
                    audit_log_id=audit_id,
                )
            if removed:
                await self.bot.audit_service.record_and_dispatch(
                    guild=guild,
                    category="roles",
                    event_type="member_role_remove",
                    title="Member Role Removed",
                    actor_id=actor_id,
                    target_id=after.id,
                    before_state=", ".join(f"@{r.name} ({r.id})" for r in removed),
                    audit_log_id=audit_id,
                )

        if before.timed_out_until != after.timed_out_until:
            actor_id, audit_id, reason = await self.bot.audit_service.find_audit_details(
                guild, discord.AuditLogAction.member_update, target_id=after.id, wait_for_delay=True
            )
            if before.timed_out_until is not None and after.timed_out_until is not None:
                ev, title = "timeout_update", "Member Timeout Duration Changed"
            elif after.timed_out_until is not None:
                ev, title = "timeout_add", "Member Timeout Added"
            else:
                ev, title = "timeout_remove", "Member Timeout Removed"
            await self.bot.audit_service.record_and_dispatch(
                guild=guild,
                category="moderation",
                event_type=ev,
                title=title,
                actor_id=actor_id,
                target_id=after.id,
                before_state=str(before.timed_out_until or "None"),
                after_state=str(after.timed_out_until or "None"),
                audit_log_id=audit_id,
                evidence_metadata={"reason": reason} if reason else None,
                severity="medium",
                show_unknown_actor=True,
            )

        if before.premium_since != after.premium_since:
            await self.bot.audit_service.record_and_dispatch(
                guild=guild,
                category="members",
                event_type="server_boost" if after.premium_since else "server_unboost",
                title="Server Boost Updated",
                target_id=after.id,
                before_state=str(before.premium_since or "None"),
                after_state=str(after.premium_since or "None"),
            )

        if before.pending != after.pending:
            await self.bot.audit_service.record_and_dispatch(
                guild=guild,
                category="members",
                event_type="membership_screening",
                title="Membership Screening Completed",
                target_id=after.id,
                before_state=f"Pending: {before.pending}",
                after_state=f"Pending: {after.pending}",
            )

        if before.guild_avatar != after.guild_avatar:
            await self.bot.audit_service.record_and_dispatch(
                guild=guild,
                category="members",
                event_type="server_avatar_change",
                title="Server Profile Avatar Changed",
                target_id=after.id,
                before_state=str(before.guild_avatar.url if before.guild_avatar else "None"),
                after_state=str(after.guild_avatar.url if after.guild_avatar else "None"),
            )

    @commands.Cog.listener()
    async def on_user_update(self, before: discord.User, after: discord.User) -> None:
        if before.name == after.name and before.avatar == after.avatar:
            return
        for guild in self.bot.guilds:
            if guild.get_member(after.id) is None:
                continue
            if before.name != after.name:
                await self.bot.audit_service.record_and_dispatch(
                    guild=guild,
                    category="members",
                    event_type="username_change",
                    title="Username Changed",
                    target_id=after.id,
                    before_state=before.name,
                    after_state=after.name,
                    dedup_key=f"uname:{guild.id}:{after.id}:{after.name}",
                )
            if before.avatar != after.avatar:
                await self.bot.audit_service.record_and_dispatch(
                    guild=guild,
                    category="members",
                    event_type="avatar_change",
                    title="Avatar Changed",
                    target_id=after.id,
                    before_state=before.display_avatar.url,
                    after_state=after.display_avatar.url,
                    dedup_key=f"avatar:{guild.id}:{after.id}:{after.avatar}",
                )

    # ------------------------------------------------------------------
    # 3. Role Activity Logs
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_guild_role_create(self, role: discord.Role) -> None:
        actor_id, audit_id = await self.bot.audit_service.find_audit_actor(
            role.guild, discord.AuditLogAction.role_create, target_id=role.id
        )
        await self.bot.audit_service.record_and_dispatch(
            guild=role.guild,
            category="roles",
            event_type="role_create",
            title=f"Role Created: @{role.name}",
            actor_id=actor_id,
            after_state=f"Name: {role.name} | Color: {role.color} | Pos: {role.position}",
            audit_log_id=audit_id,
        )

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role: discord.Role) -> None:
        actor_id, audit_id = await self.bot.audit_service.find_audit_actor(
            role.guild, discord.AuditLogAction.role_delete, target_id=role.id
        )
        await self.bot.audit_service.record_and_dispatch(
            guild=role.guild,
            category="roles",
            event_type="role_delete",
            title=f"Role Deleted: @{role.name}",
            actor_id=actor_id,
            before_state=f"Name: {role.name} | Color: {role.color} | Pos: {role.position}",
            audit_log_id=audit_id,
        )

    @commands.Cog.listener()
    async def on_guild_role_update(self, before: discord.Role, after: discord.Role) -> None:
        diffs_before: list[str] = []
        diffs_after: list[str] = []
        severity = "low"
        if before.name != after.name:
            diffs_before.append(f"Name: {before.name}")
            diffs_after.append(f"Name: {after.name}")
        if before.color != after.color:
            diffs_before.append(f"Color: {before.color}")
            diffs_after.append(f"Color: {after.color}")
        if before.position != after.position:
            diffs_before.append(f"Position: {before.position}")
            diffs_after.append(f"Position: {after.position}")
        if before.hoist != after.hoist:
            diffs_before.append(f"Hoisted: {before.hoist}")
            diffs_after.append(f"Hoisted: {after.hoist}")
        if before.mentionable != after.mentionable:
            diffs_before.append(f"Mentionable: {before.mentionable}")
            diffs_after.append(f"Mentionable: {after.mentionable}")
        if getattr(before, "display_icon", None) != getattr(after, "display_icon", None):
            diffs_before.append(f"Icon: {getattr(before, 'display_icon', None)}")
            diffs_after.append(f"Icon: {getattr(after, 'display_icon', None)}")

        dangerous_changes: list[str] = []
        if before.permissions != after.permissions:
            enabled_perms: list[str] = []
            disabled_perms: list[str] = []
            for perm, after_val in after.permissions:
                before_val = getattr(before.permissions, perm, False)
                if before_val != after_val:
                    label = perm.replace("_", " ").title()
                    if after_val:
                        enabled_perms.append(f"+{label}")
                    else:
                        disabled_perms.append(f"-{label}")
                    if perm in DANGEROUS_PERMISSIONS:
                        dangerous_changes.append(f"{'+' if after_val else '-'}{label}")
                        if perm == "administrator":
                            severity = "critical"
                        elif severity != "critical":
                            severity = "high"

            if enabled_perms:
                diffs_after.append(f"Enabled: {', '.join(enabled_perms)}")
            if disabled_perms:
                diffs_before.append(f"Disabled: {', '.join(disabled_perms)}")

        if not diffs_before and not diffs_after:
            return

        actor_id, audit_id, reason = await self.bot.audit_service.find_audit_details(
            after.guild, discord.AuditLogAction.role_update, target_id=after.id, wait_for_delay=True
        )
        await self.bot.audit_service.record_and_dispatch(
            guild=after.guild,
            category="roles",
            event_type="role_update",
            title=f"Role Updated: @{after.name}",
            actor_id=actor_id,
            before_state=" | ".join(diffs_before) if diffs_before else "No prior restrictions",
            after_state=" | ".join(diffs_after) if diffs_after else "No new permissions",
            audit_log_id=audit_id,
            evidence_metadata={
                "dangerous_permissions": ", ".join(dangerous_changes) if dangerous_changes else None,
                "reason": reason,
            },
            severity=severity,
            show_unknown_actor=True,
        )

    # ------------------------------------------------------------------
    # 4. Channel & Thread Activity Logs
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel) -> None:
        actor_id, audit_id = await self.bot.audit_service.find_audit_actor(
            channel.guild, discord.AuditLogAction.channel_create, target_id=channel.id
        )
        ev = "category_create" if isinstance(channel, discord.CategoryChannel) else "channel_create"
        await self.bot.audit_service.record_and_dispatch(
            guild=channel.guild,
            category="channels",
            event_type=ev,
            title=f"{'Category' if ev == 'category_create' else 'Channel'} Created: #{channel.name}",
            actor_id=actor_id,
            channel_id=channel.id,
            after_state=f"Type: {channel.type.name} | Category: {channel.category}",
            audit_log_id=audit_id,
        )

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel) -> None:
        actor_id, audit_id = await self.bot.audit_service.find_audit_actor(
            channel.guild, discord.AuditLogAction.channel_delete, target_id=channel.id
        )
        ev = "category_delete" if isinstance(channel, discord.CategoryChannel) else "channel_delete"
        await self.bot.audit_service.record_and_dispatch(
            guild=channel.guild,
            category="channels",
            event_type=ev,
            title=f"{'Category' if ev == 'category_delete' else 'Channel'} Deleted: #{channel.name}",
            actor_id=actor_id,
            channel_id=channel.id,
            before_state=f"Type: {channel.type.name} | Category: {channel.category}",
            audit_log_id=audit_id,
        )

    @staticmethod
    def _diff_channel_overwrites(
        before_ov: dict[Any, discord.PermissionOverwrite],
        after_ov: dict[Any, discord.PermissionOverwrite],
    ) -> tuple[list[str], list[str]]:
        b_lines: list[str] = []
        a_lines: list[str] = []
        all_targets = set(before_ov.keys()) | set(after_ov.keys())
        for target in all_targets:
            t_name = getattr(target, "name", str(getattr(target, "id", target)))
            bo = before_ov.get(target)
            ao = after_ov.get(target)
            if bo is None and ao is not None:
                a_lines.append(f"Overwrite added for {t_name}")
            elif ao is None and bo is not None:
                b_lines.append(f"Overwrite removed for {t_name}")
            elif bo is not None and ao is not None and bo != ao:
                changes: list[str] = []
                for perm, a_val in ao:
                    b_val = getattr(bo, perm, None)
                    if b_val != a_val:
                        state = "Allow" if a_val is True else ("Deny" if a_val is False else "Inherit")
                        changes.append(f"{perm}={state}")
                if changes:
                    b_lines.append(f"{t_name} permissions modified")
                    a_lines.append(f"{t_name}: {', '.join(changes[:8])}")
        return b_lines, a_lines

    @commands.Cog.listener()
    async def on_guild_channel_update(
        self, before: discord.abc.GuildChannel, after: discord.abc.GuildChannel
    ) -> None:
        b_diffs: list[str] = []
        a_diffs: list[str] = []
        if before.name != after.name:
            b_diffs.append(f"Name: {before.name}")
            a_diffs.append(f"Name: {after.name}")
        if before.category != after.category:
            b_diffs.append(f"Category: {before.category}")
            a_diffs.append(f"Category: {after.category}")
        if getattr(before, "position", None) != getattr(after, "position", None):
            b_diffs.append(f"Position: {getattr(before, 'position', None)}")
            a_diffs.append(f"Position: {getattr(after, 'position', None)}")
        if getattr(before, "type", None) != getattr(after, "type", None):
            b_diffs.append(f"Type: {getattr(before, 'type', None)}")
            a_diffs.append(f"Type: {getattr(after, 'type', None)}")
        if before.overwrites != after.overwrites:
            ov_b, ov_a = self._diff_channel_overwrites(before.overwrites, after.overwrites)
            b_diffs.extend(ov_b)
            a_diffs.extend(ov_a)
        if isinstance(before, discord.TextChannel) and isinstance(after, discord.TextChannel):
            if before.topic != after.topic:
                b_diffs.append(f"Topic: {before.topic or 'None'}")
                a_diffs.append(f"Topic: {after.topic or 'None'}")
            if before.slowmode_delay != after.slowmode_delay:
                b_diffs.append(f"Slowmode: {before.slowmode_delay}s")
                a_diffs.append(f"Slowmode: {after.slowmode_delay}s")
            if before.nsfw != after.nsfw:
                b_diffs.append(f"NSFW: {before.nsfw}")
                a_diffs.append(f"NSFW: {after.nsfw}")
        if isinstance(before, discord.VoiceChannel) and isinstance(after, discord.VoiceChannel):
            if before.bitrate != after.bitrate:
                b_diffs.append(f"Bitrate: {before.bitrate}")
                a_diffs.append(f"Bitrate: {after.bitrate}")
            if before.user_limit != after.user_limit:
                b_diffs.append(f"User limit: {before.user_limit}")
                a_diffs.append(f"User limit: {after.user_limit}")
        if not b_diffs and not a_diffs:
            return

        actor_id, audit_id, reason = await self.bot.audit_service.find_audit_details(
            after.guild, discord.AuditLogAction.channel_update, target_id=after.id, wait_for_delay=True
        )
        await self.bot.audit_service.record_and_dispatch(
            guild=after.guild,
            category="channels",
            event_type="channel_update",
            title=f"Channel Updated: #{after.name}",
            actor_id=actor_id,
            channel_id=after.id,
            before_state=" | ".join(b_diffs),
            after_state=" | ".join(a_diffs),
            audit_log_id=audit_id,
            evidence_metadata={"reason": reason} if reason else None,
            severity="medium",
            show_unknown_actor=True,
        )

    @commands.Cog.listener()
    async def on_thread_create(self, thread: discord.Thread) -> None:
        await self.bot.audit_service.record_and_dispatch(
            guild=thread.guild,
            category="channels",
            event_type="thread_create",
            title=f"Thread Created: {thread.name}",
            actor_id=thread.owner_id,
            channel_id=thread.id,
            after_state=f"Parent: <#{thread.parent_id}>",
        )

    @commands.Cog.listener()
    async def on_thread_update(self, before: discord.Thread, after: discord.Thread) -> None:
        b_diffs: list[str] = []
        a_diffs: list[str] = []
        if before.name != after.name:
            b_diffs.append(f"Name: {before.name}")
            a_diffs.append(f"Name: {after.name}")
        if before.archived != after.archived:
            b_diffs.append(f"Archived: {before.archived}")
            a_diffs.append(f"Archived: {after.archived}")
        if before.locked != after.locked:
            b_diffs.append(f"Locked: {before.locked}")
            a_diffs.append(f"Locked: {after.locked}")
        if not b_diffs:
            return
        await self.bot.audit_service.record_and_dispatch(
            guild=after.guild,
            category="channels",
            event_type="thread_update",
            title=f"Thread Updated: {after.name}",
            channel_id=after.id,
            before_state=" | ".join(b_diffs),
            after_state=" | ".join(a_diffs),
        )

    @commands.Cog.listener()
    async def on_thread_delete(self, thread: discord.Thread) -> None:
        await self.bot.audit_service.record_and_dispatch(
            guild=thread.guild,
            category="channels",
            event_type="thread_delete",
            title=f"Thread Deleted: {thread.name}",
            channel_id=thread.id,
            before_state=f"Parent: <#{thread.parent_id}>",
        )

    # ------------------------------------------------------------------
    # 5. Server Configuration Logs
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_guild_update(self, before: discord.Guild, after: discord.Guild) -> None:
        b_diffs: list[str] = []
        a_diffs: list[str] = []
        attrs = (
            ("name", "Name"),
            ("icon", "Icon"),
            ("banner", "Banner"),
            ("verification_level", "Verification"),
            ("default_notifications", "Notifications"),
            ("explicit_content_filter", "Content Filter"),
            ("afk_channel", "AFK Channel"),
            ("afk_timeout", "AFK Timeout"),
            ("system_channel", "System Channel"),
            ("rules_channel", "Rules Channel"),
            ("public_updates_channel", "Community Updates Channel"),
            ("description", "Description"),
            ("vanity_url_code", "Vanity URL"),
            ("features", "Features"),
        )
        for attr, label in attrs:
            bv = getattr(before, attr, None)
            av = getattr(after, attr, None)
            if bv != av:
                b_diffs.append(f"{label}: {bv}")
                a_diffs.append(f"{label}: {av}")
        if not b_diffs:
            return

        actor_id, audit_id, reason = await self.bot.audit_service.find_audit_details(
            after, discord.AuditLogAction.guild_update, wait_for_delay=True
        )
        await self.bot.audit_service.record_and_dispatch(
            guild=after,
            category="server",
            event_type="guild_update",
            title="Server Settings Updated",
            actor_id=actor_id,
            before_state=" | ".join(b_diffs),
            after_state=" | ".join(a_diffs),
            audit_log_id=audit_id,
            evidence_metadata={"reason": reason} if reason else None,
            severity="medium",
            show_unknown_actor=True,
        )

    @commands.Cog.listener()
    async def on_guild_emojis_update(
        self, guild: discord.Guild, before: tuple[discord.Emoji, ...], after: tuple[discord.Emoji, ...]
    ) -> None:
        await self.bot.audit_service.record_and_dispatch(
            guild=guild,
            category="server",
            event_type="emojis_update",
            title="Server Emojis Updated",
            before_state=f"Count: {len(before)}",
            after_state=f"Count: {len(after)}",
        )

    @commands.Cog.listener()
    async def on_guild_stickers_update(
        self, guild: discord.Guild, before: tuple[discord.GuildSticker, ...], after: tuple[discord.GuildSticker, ...]
    ) -> None:
        await self.bot.audit_service.record_and_dispatch(
            guild=guild,
            category="server",
            event_type="stickers_update",
            title="Server Stickers Updated",
            before_state=f"Count: {len(before)}",
            after_state=f"Count: {len(after)}",
        )

    @commands.Cog.listener()
    async def on_scheduled_event_create(self, event: discord.ScheduledEvent) -> None:
        await self.bot.audit_service.record_and_dispatch(
            guild=event.guild,
            category="server",
            event_type="scheduled_event_create",
            title=f"Scheduled Event Created: {event.name}",
            actor_id=event.creator_id,
            after_state=f"Starts: {event.start_time.isoformat()}",
        )

    @commands.Cog.listener()
    async def on_scheduled_event_update(
        self, before: discord.ScheduledEvent, after: discord.ScheduledEvent
    ) -> None:
        b_diffs: list[str] = []
        a_diffs: list[str] = []
        for attr, label in (("name", "Name"), ("status", "Status"), ("start_time", "Start"), ("location", "Location")):
            bv = getattr(before, attr, None)
            av = getattr(after, attr, None)
            if bv != av:
                b_diffs.append(f"{label}: {bv}")
                a_diffs.append(f"{label}: {av}")
        if not b_diffs:
            return
        await self.bot.audit_service.record_and_dispatch(
            guild=after.guild,
            category="server",
            event_type="scheduled_event_update",
            title=f"Scheduled Event Updated: {after.name}",
            actor_id=after.creator_id,
            before_state=" | ".join(b_diffs),
            after_state=" | ".join(a_diffs),
        )

    @commands.Cog.listener()
    async def on_scheduled_event_delete(self, event: discord.ScheduledEvent) -> None:
        await self.bot.audit_service.record_and_dispatch(
            guild=event.guild,
            category="server",
            event_type="scheduled_event_delete",
            title=f"Scheduled Event Deleted: {event.name}",
            before_state=f"Scheduled for: {event.start_time.isoformat()}",
        )

    # ------------------------------------------------------------------
    # 5b. Invite Activity Logs
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_invite_create(self, invite: discord.Invite) -> None:
        if invite.guild is None or not isinstance(invite.guild, discord.Guild):
            return
        inviter_id = invite.inviter.id if invite.inviter else None
        if inviter_id is None:
            inviter_id, audit_id = await self.bot.audit_service.find_audit_actor(
                invite.guild, discord.AuditLogAction.invite_create
            )
        else:
            audit_id = None
        await self.bot.audit_service.record_and_dispatch(
            guild=invite.guild,
            category="invites",
            event_type="invite_create",
            title=f"Invite Created: {invite.code}",
            actor_id=inviter_id,
            channel_id=invite.channel.id if invite.channel else None,
            after_state=f"Code: `{invite.code}` | Max Uses: {invite.max_uses or 'Unlimited'} | Max Age: {invite.max_age or 'Never'}s | Temporary: {invite.temporary}",
            audit_log_id=audit_id,
            dedup_key=f"inv_create:{invite.code}",
        )

    @commands.Cog.listener()
    async def on_invite_delete(self, invite: discord.Invite) -> None:
        if invite.guild is None or not isinstance(invite.guild, discord.Guild):
            return
        actor_id, audit_id = await self.bot.audit_service.find_audit_actor(
            invite.guild, discord.AuditLogAction.invite_delete, wait_for_delay=True
        )
        await self.bot.audit_service.record_and_dispatch(
            guild=invite.guild,
            category="invites",
            event_type="invite_delete",
            title=f"Invite Deleted / Expired: {invite.code}",
            actor_id=actor_id,
            channel_id=invite.channel.id if invite.channel else None,
            before_state=f"Code: `{invite.code}`",
            audit_log_id=audit_id,
            dedup_key=f"inv_del:{invite.code}",
            show_unknown_actor=True,
        )

    @commands.Cog.listener()
    async def on_guild_integrations_update(self, guild: discord.Guild) -> None:
        await self.bot.audit_service.record_and_dispatch(
            guild=guild,
            category="server",
            event_type="integrations_update",
            title="Server Integrations Updated",
        )

    @commands.Cog.listener()
    async def on_webhooks_update(self, channel: discord.abc.GuildChannel) -> None:
        actor_id, audit_id = await self.bot.audit_service.find_audit_actor(
            channel.guild, discord.AuditLogAction.webhook_update
        )
        await self.bot.audit_service.record_and_dispatch(
            guild=channel.guild,
            category="server",
            event_type="webhooks_update",
            title=f"Webhooks Updated in #{channel.name}",
            actor_id=actor_id,
            channel_id=channel.id,
            audit_log_id=audit_id,
        )

    @commands.Cog.listener()
    async def on_automod_rule_create(self, rule: discord.AutoModRule) -> None:
        await self.bot.audit_service.record_and_dispatch(
            guild=rule.guild,
            category="automod",
            event_type="discord_automod_rule_create",
            title=f"Native AutoMod Rule Created: {rule.name}",
            actor_id=rule.creator_id,
        )

    @commands.Cog.listener()
    async def on_automod_rule_update(self, rule: discord.AutoModRule) -> None:
        await self.bot.audit_service.record_and_dispatch(
            guild=rule.guild,
            category="automod",
            event_type="discord_automod_rule_update",
            title=f"Native AutoMod Rule Updated: {rule.name}",
            actor_id=rule.creator_id,
        )

    @commands.Cog.listener()
    async def on_automod_rule_delete(self, rule: discord.AutoModRule) -> None:
        await self.bot.audit_service.record_and_dispatch(
            guild=rule.guild,
            category="automod",
            event_type="discord_automod_rule_delete",
            title=f"Native AutoMod Rule Deleted: {rule.name}",
            actor_id=rule.creator_id,
        )

    # ------------------------------------------------------------------
    # 6. Voice Activity Logs
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_voice_state_update(
        self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState
    ) -> None:
        guild = member.guild
        if before.channel != after.channel:
            actor_id: Optional[int] = member.id
            audit_id: Optional[int] = None
            if before.channel is None and after.channel is not None:
                ev, title = "voice_join", "Joined Voice Channel"
                ch_id = after.channel.id
                b_txt, a_txt = "None", f"#{after.channel.name}"
            elif before.channel is not None and after.channel is None:
                ev, title = "voice_leave", "Left Voice Channel"
                ch_id = before.channel.id
                b_txt, a_txt = f"#{before.channel.name}", "None"
                mod_id, mod_audit = await self.bot.audit_service.find_audit_actor(
                    guild, discord.AuditLogAction.member_disconnect, max_age_seconds=5.0
                )
                if mod_id is not None:
                    actor_id, audit_id = mod_id, mod_audit
            else:
                ev, title = "voice_switch", "Moved / Switched Voice Channel"
                ch_id = after.channel.id if after.channel else None
                b_txt = f"#{before.channel.name}" if before.channel else "None"
                a_txt = f"#{after.channel.name}" if after.channel else "None"
                mod_id, mod_audit = await self.bot.audit_service.find_audit_actor(
                    guild, discord.AuditLogAction.member_move, max_age_seconds=5.0
                )
                if mod_id is not None:
                    actor_id, audit_id = mod_id, mod_audit

            await self.bot.audit_service.record_and_dispatch(
                guild=guild,
                category="voice",
                event_type=ev,
                title=title,
                actor_id=actor_id,
                target_id=member.id,
                channel_id=ch_id,
                before_state=b_txt,
                after_state=a_txt,
                audit_log_id=audit_id,
                dispatch_to_discord=True,
            )

        voice_flags = (
            ("self_mute", "Self Mute"),
            ("self_deaf", "Self Deafen"),
            ("mute", "Server Mute"),
            ("deaf", "Server Deafen"),
            ("self_video", "Camera Video"),
            ("self_stream", "Go Live Stream"),
        )
        for attr, label in voice_flags:
            bv = getattr(before, attr, False)
            av = getattr(after, attr, False)
            if bv != av:
                v_actor = member.id
                v_audit = None
                if attr in ("mute", "deaf"):
                    mod_id, mod_audit = await self.bot.audit_service.find_audit_actor(
                        guild, discord.AuditLogAction.member_update, target_id=member.id, max_age_seconds=5.0
                    )
                    if mod_id is not None:
                        v_actor, v_audit = mod_id, mod_audit
                await self.bot.audit_service.record_and_dispatch(
                    guild=guild,
                    category="voice",
                    event_type=f"voice_{attr}",
                    title=f"Voice {label} {'Enabled' if av else 'Disabled'}",
                    actor_id=v_actor,
                    target_id=member.id,
                    channel_id=after.channel.id if after.channel else None,
                    before_state=str(bv),
                    after_state=str(av),
                    audit_log_id=v_audit,
                    dispatch_to_discord=True,
                )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AuditCog(bot))
