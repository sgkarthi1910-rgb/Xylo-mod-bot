"""Comprehensive Discord Gateway audit event listeners."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import discord
from discord.ext import commands, tasks

logger = logging.getLogger("modbot.audit_cog")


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
        if isinstance(message.channel, discord.Thread):
            await self.bot.audit_service.record_and_dispatch(
                guild=message.guild,
                category="messages",
                event_type="thread_reply",
                title="Thread Reply",
                actor_id=message.author.id,
                channel_id=message.channel.id,
                message_id=message.id,
                after_state=(message.content or "*[Attachment/Embed]*")[:1000],
                dedup_key=f"thread_msg:{message.id}",
                dispatch_to_discord=False,
            )

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message) -> None:
        if before.guild is None or before.author.bot:
            return
        if before.content == after.content and before.pinned == after.pinned:
            return

        if before.pinned != after.pinned:
            ev = "message_pin" if after.pinned else "message_unpin"
            await self.bot.audit_service.record_and_dispatch(
                guild=before.guild,
                category="messages",
                event_type=ev,
                title=f"Message {'Pinned' if after.pinned else 'Unpinned'}",
                actor_id=after.author.id,
                channel_id=after.channel.id,
                message_id=after.id,
                after_state=(after.content or "*[No text]*")[:1000],
                dedup_key=f"{ev}:{after.id}:{after.pinned}",
            )
            return

        await self.bot.audit_service.record_and_dispatch(
            guild=before.guild,
            category="messages",
            event_type="message_edit",
            title="Message Edited",
            actor_id=before.author.id,
            channel_id=before.channel.id,
            message_id=before.id,
            before_state=before.content or "*[Unavailable / Empty]*",
            after_state=after.content or "*[Empty]*",
            evidence_metadata={
                "EDITOR": f"{before.author} ({before.author.id})",
                "CHANNEL": f"#{getattr(before.channel, 'name', before.channel.id)}",
                "CREATED": before.created_at.isoformat(),
            },
            dedup_key=f"edit:{before.id}:{after.edited_at}",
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

        actor_id, audit_id = await self.bot.audit_service.find_audit_actor(
            guild,
            discord.AuditLogAction.message_delete,
            target_id=cached.author.id if cached else None,
        )
        attachments = [a.filename for a in cached.attachments] if cached else []
        embeds_cnt = len(cached.embeds) if cached else 0
        before_text = (
            (cached.content or "*[No text content]*")
            if cached is not None
            else "*[Content unavailable — message not in cache]*"
        )

        await self.bot.audit_service.record_and_dispatch(
            guild=guild,
            category="messages",
            event_type="message_delete",
            title="Message Deleted",
            actor_id=actor_id,
            target_id=cached.author.id if cached else None,
            channel_id=payload.channel_id,
            message_id=payload.message_id,
            before_state=before_text,
            audit_log_id=audit_id,
            evidence_metadata={
                "attachments": ", ".join(attachments) if attachments else None,
                "embeds": embeds_cnt if embeds_cnt else None,
                "created_at": cached.created_at.isoformat() if cached else None,
            },
            dedup_key=f"del:{payload.message_id}",
        )

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent) -> None:
        if payload.guild_id is None:
            return
        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return

        actor_id, audit_id = await self.bot.audit_service.find_audit_actor(
            guild, discord.AuditLogAction.message_bulk_delete
        )
        await self.bot.audit_service.record_and_dispatch(
            guild=guild,
            category="messages",
            event_type="bulk_message_delete",
            title="Bulk Messages Deleted",
            actor_id=actor_id,
            channel_id=payload.channel_id,
            before_state=f"Deleted {len(payload.message_ids)} message(s) ({len(payload.cached_messages)} cached).",
            audit_log_id=audit_id,
            evidence_metadata={"count": len(payload.message_ids)},
            dedup_key=f"bulkdel:{payload.channel_id}:{len(payload.message_ids)}",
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
        actor_id, audit_id = await self.bot.audit_service.find_audit_actor(
            member.guild, discord.AuditLogAction.kick, target_id=member.id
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
            dedup_key=f"leave:{member.guild.id}:{member.id}",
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
            actor_id, audit_id = await self.bot.audit_service.find_audit_actor(
                guild, discord.AuditLogAction.member_update, target_id=after.id
            )
            is_set = after.timed_out_until is not None
            await self.bot.audit_service.record_and_dispatch(
                guild=guild,
                category="moderation",
                event_type="timeout_add" if is_set else "timeout_remove",
                title="Member Timeout Added" if is_set else "Member Timeout Removed",
                actor_id=actor_id,
                target_id=after.id,
                before_state=str(before.timed_out_until or "None"),
                after_state=str(after.timed_out_until or "None"),
                audit_log_id=audit_id,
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
        if before.name != after.name:
            diffs_before.append(f"Name: {before.name}")
            diffs_after.append(f"Name: {after.name}")
        if before.color != after.color:
            diffs_before.append(f"Color: {before.color}")
            diffs_after.append(f"Color: {after.color}")
        if before.permissions != after.permissions:
            diffs_before.append(f"Perms: {before.permissions.value}")
            diffs_after.append(f"Perms: {after.permissions.value}")
        if before.position != after.position:
            diffs_before.append(f"Position: {before.position}")
            diffs_after.append(f"Position: {after.position}")
        if before.hoist != after.hoist:
            diffs_before.append(f"Hoisted: {before.hoist}")
            diffs_after.append(f"Hoisted: {after.hoist}")
        if not diffs_before:
            return

        actor_id, audit_id = await self.bot.audit_service.find_audit_actor(
            after.guild, discord.AuditLogAction.role_update, target_id=after.id
        )
        await self.bot.audit_service.record_and_dispatch(
            guild=after.guild,
            category="roles",
            event_type="role_update",
            title=f"Role Updated: @{after.name}",
            actor_id=actor_id,
            before_state=" | ".join(diffs_before),
            after_state=" | ".join(diffs_after),
            audit_log_id=audit_id,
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
        if before.overwrites != after.overwrites:
            b_diffs.append(f"Overwrites count: {len(before.overwrites)}")
            a_diffs.append(f"Overwrites count: {len(after.overwrites)}")
        if isinstance(before, discord.TextChannel) and isinstance(after, discord.TextChannel):
            if before.topic != after.topic:
                b_diffs.append(f"Topic: {before.topic or 'None'}")
                a_diffs.append(f"Topic: {after.topic or 'None'}")
            if before.slowmode_delay != after.slowmode_delay:
                b_diffs.append(f"Slowmode: {before.slowmode_delay}s")
                a_diffs.append(f"Slowmode: {after.slowmode_delay}s")
        if isinstance(before, discord.VoiceChannel) and isinstance(after, discord.VoiceChannel):
            if before.bitrate != after.bitrate:
                b_diffs.append(f"Bitrate: {before.bitrate}")
                a_diffs.append(f"Bitrate: {after.bitrate}")
            if before.user_limit != after.user_limit:
                b_diffs.append(f"User limit: {before.user_limit}")
                a_diffs.append(f"User limit: {after.user_limit}")
        if not b_diffs:
            return

        actor_id, audit_id = await self.bot.audit_service.find_audit_actor(
            after.guild, discord.AuditLogAction.channel_update, target_id=after.id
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
            ("verification_level", "Verification"),
            ("default_notifications", "Notifications"),
            ("explicit_content_filter", "Content Filter"),
            ("afk_channel", "AFK Channel"),
            ("afk_timeout", "AFK Timeout"),
            ("description", "Description"),
            ("vanity_url_code", "Vanity URL"),
        )
        for attr, label in attrs:
            bv = getattr(before, attr, None)
            av = getattr(after, attr, None)
            if bv != av:
                b_diffs.append(f"{label}: {bv}")
                a_diffs.append(f"{label}: {av}")
        if not b_diffs:
            return

        actor_id, audit_id = await self.bot.audit_service.find_audit_actor(
            after, discord.AuditLogAction.guild_update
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
    async def on_scheduled_event_delete(self, event: discord.ScheduledEvent) -> None:
        await self.bot.audit_service.record_and_dispatch(
            guild=event.guild,
            category="server",
            event_type="scheduled_event_delete",
            title=f"Scheduled Event Deleted: {event.name}",
            before_state=f"Scheduled for: {event.start_time.isoformat()}",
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
            if before.channel is None and after.channel is not None:
                ev, title = "voice_join", "Joined Voice Channel"
                ch_id = after.channel.id
                b_txt, a_txt = "None", f"#{after.channel.name}"
            elif before.channel is not None and after.channel is None:
                ev, title = "voice_leave", "Left Voice Channel"
                ch_id = before.channel.id
                b_txt, a_txt = f"#{before.channel.name}", "None"
            else:
                ev, title = "voice_switch", "Switched Voice Channel"
                ch_id = after.channel.id if after.channel else None
                b_txt = f"#{before.channel.name}" if before.channel else "None"
                a_txt = f"#{after.channel.name}" if after.channel else "None"

            await self.bot.audit_service.record_and_dispatch(
                guild=guild,
                category="voice",
                event_type=ev,
                title=title,
                actor_id=member.id,
                channel_id=ch_id,
                before_state=b_txt,
                after_state=a_txt,
                dispatch_to_discord=False,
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
                await self.bot.audit_service.record_and_dispatch(
                    guild=guild,
                    category="voice",
                    event_type=f"voice_{attr}",
                    title=f"Voice {label} {'Enabled' if av else 'Disabled'}",
                    actor_id=member.id,
                    channel_id=after.channel.id if after.channel else None,
                    before_state=str(bv),
                    after_state=str(av),
                    dispatch_to_discord=False,
                )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AuditCog(bot))
