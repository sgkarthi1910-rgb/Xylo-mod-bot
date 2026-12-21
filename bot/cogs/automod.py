"""Automatic moderation listeners, raid lockdown, and AutoMod management commands."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Literal, Optional

import discord
from discord import app_commands
from discord.ext import commands

from services.automod_service import AutoModService
from utils.checks import require_bot_permissions, require_staff_level
from utils.converters import format_duration, sanitize_reason
from utils.embeds import error_embed, info_embed, success_embed, warning_embed
from utils.permissions import StaffLevel

AUTOMOD_FEATURES = (
    "enabled",
    "anti_spam",
    "anti_flood",
    "duplicate_detection",
    "mention_spam",
    "emoji_spam",
    "suspicious_links",
    "invite_links",
    "bad_words",
    "anti_abuse",
    "excessive_caps",
    "repeated_chars",
    "new_account_protection",
    "impersonation_protection",
    "raid_detection",
    "mass_bot_join",
    "auto_escalation",
)


class AutoModCog(commands.Cog, name="AutoMod"):
    """Real-time AutoMod listeners, raid lockdown, and slash command controls."""

    automod_group = app_commands.Group(
        name="automod",
        description="Configure and inspect automatic moderation features.",
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._blocked_cache: dict[int, tuple[list[str], list[str]]] = {}
        self._processed_events: dict[str, float] = {}

    async def _get_blocked_lists(self, guild_id: int) -> tuple[list[str], list[str]]:
        cached = self._blocked_cache.get(guild_id)
        if cached is not None:
            return cached
        blocked_rows = await self.bot.db.get_blocked_items(guild_id)
        words = [r["value"] for r in blocked_rows if r["item_type"] == "word"]
        domains = [r["value"] for r in blocked_rows if r["item_type"] == "domain"]
        self._blocked_cache[guild_id] = (words, domains)
        return words, domains

    def _mark_event_processed(self, event_key: str, ttl: float = 30.0) -> bool:
        import time
        now = time.monotonic()
        expired = [k for k, ts in self._processed_events.items() if now - ts > ttl]
        for k in expired:
            self._processed_events.pop(k, None)
        if event_key in self._processed_events:
            return True
        self._processed_events[event_key] = now
        return False

    async def _evaluate_and_handle_message(
        self, message: discord.Message, event_key: str
    ) -> None:
        if message.guild is None or not isinstance(message.author, discord.Member):
            return
        if message.author.bot:
            return
        if self._mark_event_processed(event_key):
            return

        config = await self.bot.db.ensure_automod_config(message.guild.id)
        is_wl = await self.bot.db.is_member_whitelisted(message.guild.id, message.author.id)
        if AutoModService.is_exempt(message.author, message.channel.id, config, is_whitelisted_member=is_wl):
            self.bot.logger.debug(
                "AutoMod skipped exempt member %s (%s) in guild %s",
                message.author,
                message.author.id,
                message.guild.id,
            )
            return

        blocked_words, blocked_domains = await self._get_blocked_lists(message.guild.id)
        mention_count = len(message.mentions) + len(message.role_mentions) + (
            1 if message.mention_everyone else 0
        )
        match = self.bot.automod_service.check_message_rules(
            guild_id=message.guild.id,
            user_id=message.author.id,
            content=message.content or "",
            mention_count=mention_count,
            config=config,
            role_mention_count=len(message.role_mentions),
            mention_everyone=message.mention_everyone,
            blocked_words=blocked_words,
            blocked_domains=blocked_domains,
        )
        if match is None:
            return

        member = message.author
        print(
            f"[DM DEBUG] Moderation triggered | event=automod_{match.rule_name} | "
            f"guild_id={message.guild.id} | channel_id={message.channel.id} | "
            f"message_id={message.id} | violations={match.violation_count}"
        )
        print(
            f"[DM DEBUG] Member identified | user_id={member.id} | "
            f"member={member} | type={type(member).__name__}"
        )

        deleted = False
        if match.delete_message:
            try:
                await message.delete()
                deleted = True
            except discord.HTTPException as exc:
                self.bot.logger.warning(
                    "AutoMod failed to delete message %s in #%s (%s): %s",
                    message.id,
                    getattr(message.channel, "name", message.channel.id),
                    message.guild.id,
                    exc,
                )

        if match.rule_name == "bad_words":
            try:
                await message.channel.send(
                    f"⚠️ {member.mention}, your message was removed — {match.details}",
                    delete_after=8.0,
                )
            except discord.HTTPException as exc:
                self.bot.logger.warning(
                    "AutoMod failed to send channel warning in #%s (%s): %s",
                    getattr(message.channel, "name", message.channel.id),
                    message.guild.id,
                    exc,
                )

        if config.get("auto_escalation", 1) and self.bot.user:
            await self.bot.punishment_service.apply_automod_escalation(
                guild=message.guild,
                member=member,
                bot_user=self.bot.user,
                rule_name=match.rule_name,
                details=match.details,
                category=match.category,
                severity=match.severity,
                confidence=match.confidence,
                evidence=match.evidence,
                incident_hash=f"{match.incident_hash}:{message.id}",
                channel=message.channel,
                violation_count=match.violation_count,
                detected_terms=match.detected_terms,
                message_deleted=deleted,
            )
        elif self.bot.user:
            active_warns = await self.bot.db.get_warnings(message.guild.id, member.id, active_only=True)
            total_warnings = len(active_warns) + match.violation_count
            print(
                f"[DM DEBUG] Warning calculated | user_id={member.id} | "
                f"rule={match.rule_name} | total_warnings={total_warnings} | auto_escalation=0"
            )
            extra = {
                "Total Violations": str(match.violation_count),
                "Warning Count": str(total_warnings),
            }
            if match.detected_terms:
                extra["Detected Terms"] = "\n".join(f"- {t}" for t in match.detected_terms[:15])
            if deleted:
                extra["Message Action"] = "Deleted"
            detected_summary = ", ".join(match.detected_terms[:15]) if match.detected_terms else None
            await self.bot.logging_service.log_action(
                guild=message.guild,
                moderator=self.bot.user,
                target=member,
                action=f"automod_{match.rule_name}",
                reason=match.details,
                channel=message.channel,
                is_automod=True,
                severity=match.severity,
                confidence=match.confidence,
                evidence=match.evidence,
                extra_fields=extra,
                notify_target=True,
                detected_content=detected_summary,
                warnings_applied=total_warnings,
            )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        await self._evaluate_and_handle_message(message, f"msg:{message.id}")

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message) -> None:
        if before.content == after.content:
            return
        await self._evaluate_and_handle_message(
            after, f"edit:{after.id}:{getattr(after, 'edited_at', '')}"
        )

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        config = await self.bot.db.ensure_automod_config(member.guild.id)
        protected_names = [member.guild.owner.display_name] if member.guild.owner else []
        if self.bot.user:
            protected_names.append(self.bot.user.name)

        matches = self.bot.automod_service.check_member_join(
            guild_id=member.guild.id,
            account_created_at=member.created_at,
            config=config,
            is_bot=member.bot,
            display_name=member.display_name,
            protected_names=protected_names,
        )
        if not matches or not self.bot.user:
            return

        for match in matches:
            await self.bot.logging_service.log_action(
                guild=member.guild,
                moderator=self.bot.user,
                target=member,
                action=f"automod_{match.rule_name}",
                reason=match.details,
                is_automod=True,
                severity=match.severity,
                confidence=match.confidence,
            )

            # Trigger automatic raid lockdown if raid or mass bot join detected
            if match.rule_name in {"raid_detection", "mass_bot_join"}:
                active_raid = await self.bot.db.get_active_raid(member.guild.id)
                if active_raid is None:
                    lock_secs = int(config.get("lockdown_duration_seconds", 600))
                    lock_until = (
                        datetime.now(timezone.utc) + timedelta(seconds=lock_secs)
                    ).isoformat()
                    await self.bot.db.create_raid_event(
                        guild_id=member.guild.id,
                        join_count=int(config.get("raid_join_threshold", 6)),
                        lockdown_until=lock_until,
                        details=match.details,
                    )
                    locked = await self.bot.punishment_service.apply_guild_lockdown(
                        member.guild, f"Automatic Raid Lockdown: {match.details}"
                    )
                    alert = warning_embed(
                        "🚨 Automatic Raid Lockdown Triggered",
                        f"**Reason:** {match.details}\n"
                        f"**Channels Locked:** {locked}\n"
                        f"**Auto-Expires In:** {format_duration(lock_secs)}\n"
                        "Use `/unlockdown` to lift early.",
                    )
                    await self.bot.logging_service.send_alert_embed(
                        member.guild, "raid_alert_channel_id", alert
                    )

                # Restrict suspicious new member during raid instead of mass-kicking/banning
                if not member.bot:
                    try:
                        await member.timeout(
                            datetime.now(timezone.utc) + timedelta(minutes=15),
                            reason="Restricted during automatic raid protection.",
                        )
                    except discord.HTTPException:
                        pass

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        """Detect suspicious nickname changes / impersonation attempts."""
        if after.bot or before.display_name == after.display_name:
            return
        config = await self.bot.db.ensure_automod_config(after.guild.id)
        if not config.get("enabled", 1) or not config.get("impersonation_protection", 1):
            return
        if after.id == after.guild.owner_id or after.guild_permissions.administrator:
            return

        protected = []
        if after.guild.owner:
            protected.append(after.guild.owner.display_name.lower())
        if self.bot.user:
            protected.append(self.bot.user.name.lower())

        new_lower = after.display_name.strip().lower()
        if any(p and len(p) >= 3 and (new_lower == p or p in new_lower) for p in protected):
            if self.bot.user:
                await self.bot.logging_service.log_action(
                    guild=after.guild,
                    moderator=self.bot.user,
                    target=after,
                    action="security_impersonation",
                    reason=f"Suspicious nickname change `{before.display_name}` → `{after.display_name}`.",
                    is_automod=True,
                    severity="high",
                    confidence=0.82,
                )

    @automod_group.command(name="enable", description="Enable AutoMod globally for this server.")
    @require_staff_level(StaffLevel.LEADER)
    async def enable(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        await self.bot.db.update_automod_config(interaction.guild.id, enabled=1)
        await interaction.followup.send(
            embed=success_embed("AutoMod Enabled", "Automatic moderation is now **ENABLED**.")
        )

    @automod_group.command(name="disable", description="Disable AutoMod globally for this server.")
    @require_staff_level(StaffLevel.LEADER)
    async def disable(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        await self.bot.db.update_automod_config(interaction.guild.id, enabled=0)
        await interaction.followup.send(
            embed=warning_embed("AutoMod Disabled", "Automatic moderation is now **DISABLED**.")
        )

    @automod_group.command(name="sensitivity", description="Set AutoMod detection sensitivity (low, medium, high).")
    @app_commands.describe(level="Detection sensitivity level")
    @require_staff_level(StaffLevel.LEADER)
    async def sensitivity(
        self, interaction: discord.Interaction, level: Literal["low", "medium", "high"]
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        conf_map = {"low": 0.80, "medium": 0.65, "high": 0.50}
        await self.bot.db.update_automod_config(
            interaction.guild.id, sensitivity=level, confidence_threshold=conf_map[level]
        )
        await interaction.followup.send(
            embed=success_embed(
                "Sensitivity Updated",
                f"AutoMod sensitivity set to **{level.upper()}** (confidence threshold: `{conf_map[level]*100:.0f}%`).",
            )
        )

    @automod_group.command(name="whitelist", description="Add or remove a member from the AutoMod whitelist.")
    @app_commands.describe(member="Member to whitelist or unwhitelist", action="add or remove")
    @require_staff_level(StaffLevel.HEAD_MODERATOR)
    async def whitelist(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        action: Literal["add", "remove"],
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        wl = action == "add"
        await self.bot.db.set_member_whitelist(
            interaction.guild.id, member.id, wl, interaction.user.id
        )
        await interaction.followup.send(
            embed=success_embed(
                "Whitelist Updated",
                f"**{member}** has been **{'added to' if wl else 'removed from'}** the AutoMod whitelist.",
            )
        )

    @automod_group.command(name="blacklist", description="Add or remove a blocked word or malicious domain.")
    @app_commands.describe(
        item_type="word or domain",
        action="add or remove",
        value="Word/phrase or domain (e.g. evil.com)",
        severity="Severity level when detected",
    )
    @require_staff_level(StaffLevel.HEAD_MODERATOR)
    async def blacklist(
        self,
        interaction: discord.Interaction,
        item_type: Literal["word", "domain"],
        action: Literal["add", "remove"],
        value: str,
        severity: Literal["low", "medium", "high", "critical"] = "medium",
    ) -> None:
        assert interaction.guild is not None
        cleaned = value.strip().lower()
        if not cleaned:
            await interaction.response.send_message(embed=error_embed("Invalid Value", "Provide a non-empty value."), ephemeral=True)
            return

        await interaction.response.defer()
        if action == "add":
            await self.bot.db.add_blocked_item(
                interaction.guild.id, item_type, cleaned, interaction.user.id, severity
            )
            msg = f"Added `{cleaned}` to blocked **{item_type}s** (`{severity}`)."
        else:
            await self.bot.db.remove_blocked_item(interaction.guild.id, item_type, cleaned)
            msg = f"Removed `{cleaned}` from blocked **{item_type}s**."

        self._blocked_cache.pop(interaction.guild.id, None)
        self.bot.automod_service.invalidate_blacklist_cache(interaction.guild.id)

        await interaction.followup.send(embed=success_embed("Blacklist Updated", msg))

    @automod_group.command(name="test", description="Test a sample message against current AutoMod rules.")
    @app_commands.describe(sample_text="Sample message text to evaluate")
    @require_staff_level(StaffLevel.MODERATOR)
    async def test(self, interaction: discord.Interaction, sample_text: str) -> None:
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        cfg = await self.bot.db.ensure_automod_config(interaction.guild.id)
        blocked_rows = await self.bot.db.get_blocked_items(interaction.guild.id)
        blocked_words = [r["value"] for r in blocked_rows if r["item_type"] == "word"]
        blocked_domains = [r["value"] for r in blocked_rows if r["item_type"] == "domain"]

        # Use a temporary AutoModService so test does not pollute live spam buckets
        temp_svc = AutoModService()
        match = temp_svc.check_message_rules(
            guild_id=interaction.guild.id,
            user_id=0,
            content=sample_text,
            mention_count=sample_text.count("@"),
            config=cfg,
            blocked_words=blocked_words,
            blocked_domains=blocked_domains,
        )
        if match is None:
            await interaction.followup.send(
                embed=success_embed("AutoMod Test: Clean", "No AutoMod rules were triggered by that text."),
                ephemeral=True,
            )
            return

        extra_terms = ""
        if match.detected_terms:
            extra_terms = (
                f"\n**Violations Detected:** {match.violation_count}\n"
                f"**Detected Terms:** {', '.join(match.detected_terms)}"
            )
        embed = warning_embed(
            f"AutoMod Test: Triggered `{match.rule_name}`",
            f"**Category:** {match.category}\n"
            f"**Severity:** {match.severity.upper()}\n"
            f"**Confidence:** {match.confidence * 100:.0f}%\n"
            f"**Details:** {match.details}{extra_terms}",
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @automod_group.command(name="settings", description="View all AutoMod thresholds, sensitivity, and decay settings.")
    @require_staff_level(StaffLevel.MODERATOR)
    async def settings(self, interaction: discord.Interaction) -> None:
        await self._send_status_embed(interaction)

    @automod_group.command(name="status", description="View current AutoMod feature toggles and thresholds.")
    @require_staff_level(StaffLevel.MODERATOR)
    async def status(self, interaction: discord.Interaction) -> None:
        await self._send_status_embed(interaction)

    async def _send_status_embed(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        cfg = await self.bot.db.ensure_automod_config(interaction.guild.id)
        blocked_rows = await self.bot.db.get_blocked_items(interaction.guild.id)

        toggle_lines = [
            f"`{feat}`: {'🟢 ON' if cfg.get(feat, 0) else '🔴 OFF'}"
            for feat in AUTOMOD_FEATURES
        ]
        embed = info_embed(
            f"AutoMod Status — {interaction.guild.name}",
            "\n".join(toggle_lines),
        )
        embed.add_field(
            name="Sensitivity & Scoring",
            value=(
                f"Sensitivity: **{str(cfg.get('sensitivity', 'medium')).upper()}**\n"
                f"Confidence Threshold: `{float(cfg.get('confidence_threshold', 0.65))*100:.0f}%`\n"
                f"Violation Decay: `{cfg.get('violation_decay_hours', 24)}h`\n"
                f"Lockdown Duration: `{format_duration(int(cfg.get('lockdown_duration_seconds', 600)))}`"
            ),
            inline=True,
        )
        embed.add_field(
            name="Thresholds",
            value=(
                f"Spam: `{cfg['spam_threshold']}` / `{cfg['spam_window_seconds']}s`\n"
                f"Flood: `{cfg['flood_threshold']}` / `{cfg['flood_window_seconds']}s`\n"
                f"Mentions: `{cfg['mention_limit']}` | Emojis: `{cfg['emoji_limit']}`\n"
                f"Caps: `{cfg['caps_percentage']}%` (min `{cfg['caps_min_length']}`)\n"
                f"Repeated chars: `{cfg['repeated_char_limit']}`\n"
                f"Min age: `{cfg['min_account_age_hours']}h` | Raid: `{cfg['raid_join_threshold']}/{cfg['raid_window_seconds']}s`"
            ),
            inline=True,
        )
        embed.add_field(
            name="Lists",
            value=(
                f"Blocked words: `{len(cfg['bad_words_list']) + sum(1 for r in blocked_rows if r['item_type']=='word')}` | "
                f"Blocked domains: `{sum(1 for r in blocked_rows if r['item_type']=='domain')}` | "
                f"Allowed domains: `{len(cfg['allowed_domains'])}`"
            ),
            inline=False,
        )
        await interaction.followup.send(embed=embed)

    @automod_group.command(name="toggle", description="Enable or disable an AutoMod feature independently.")
    @app_commands.describe(feature="AutoMod feature name", enabled="True to enable, False to disable")
    @require_staff_level(StaffLevel.LEADER)
    async def toggle(
        self,
        interaction: discord.Interaction,
        feature: Literal[
            "enabled",
            "anti_spam",
            "anti_flood",
            "duplicate_detection",
            "mention_spam",
            "emoji_spam",
            "suspicious_links",
            "invite_links",
            "bad_words",
            "anti_abuse",
            "excessive_caps",
            "repeated_chars",
            "new_account_protection",
            "impersonation_protection",
            "raid_detection",
            "mass_bot_join",
            "auto_escalation",
        ],
        enabled: bool,
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        await self.bot.db.update_automod_config(
            interaction.guild.id, **{feature: 1 if enabled else 0}
        )
        await interaction.followup.send(
            embed=success_embed(
                "AutoMod Updated",
                f"`{feature}` is now **{'ENABLED' if enabled else 'DISABLED'}**.",
            )
        )

    @automod_group.command(name="allow_domain", description="Allow or remove a domain from suspicious-link filtering.")
    @app_commands.describe(domain="Domain name (e.g. github.com)", allow="True to allow, False to remove")
    @require_staff_level(StaffLevel.HEAD_MODERATOR)
    async def allow_domain(
        self, interaction: discord.Interaction, domain: str, allow: bool = True
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        cleaned = domain.strip().lower().lstrip(".")
        cfg = await self.bot.db.ensure_automod_config(interaction.guild.id)
        domains: list[str] = list(cfg["allowed_domains"])
        if allow and cleaned not in domains:
            domains.append(cleaned)
        elif not allow:
            domains = [d for d in domains if d != cleaned]
        await self.bot.db.update_automod_config(interaction.guild.id, allowed_domains=domains)
        await interaction.followup.send(
            embed=success_embed(
                "Domain List Updated",
                f"`{cleaned}` {'added to' if allow else 'removed from'} allowed domains.",
            )
        )

    @automod_group.command(name="ignore_channel", description="Toggle AutoMod exemption for a text channel.")
    @app_commands.describe(channel="Channel to exempt or un-exempt")
    @require_staff_level(StaffLevel.HEAD_MODERATOR)
    async def ignore_channel(
        self, interaction: discord.Interaction, channel: discord.TextChannel
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        cfg = await self.bot.db.ensure_automod_config(interaction.guild.id)
        channels: list[int] = [int(c) for c in cfg["ignored_channels"]]
        if channel.id in channels:
            channels.remove(channel.id)
            msg = f"{channel.mention} is no longer ignored by AutoMod."
        else:
            channels.append(channel.id)
            msg = f"{channel.mention} is now ignored by AutoMod."
        await self.bot.db.update_automod_config(interaction.guild.id, ignored_channels=channels)
        await interaction.followup.send(embed=success_embed("Ignored Channels Updated", msg))

    @automod_group.command(name="ignore_role", description="Toggle AutoMod exemption for a role.")
    @app_commands.describe(role="Role to exempt or un-exempt")
    @require_staff_level(StaffLevel.HEAD_MODERATOR)
    async def ignore_role(self, interaction: discord.Interaction, role: discord.Role) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        cfg = await self.bot.db.ensure_automod_config(interaction.guild.id)
        roles: list[int] = [int(r) for r in cfg["ignored_roles"]]
        if role.id in roles:
            roles.remove(role.id)
            msg = f"{role.mention} is no longer ignored by AutoMod."
        else:
            roles.append(role.id)
            msg = f"{role.mention} is now ignored by AutoMod."
        await self.bot.db.update_automod_config(interaction.guild.id, ignored_roles=roles)
        await interaction.followup.send(embed=success_embed("Ignored Roles Updated", msg))

    @automod_group.command(name="threshold", description="Update numeric thresholds for AutoMod rules.")
    @app_commands.describe(setting="Threshold setting name", value="New integer value")
    @require_staff_level(StaffLevel.LEADER)
    async def threshold(
        self,
        interaction: discord.Interaction,
        setting: Literal[
            "spam_threshold",
            "spam_window_seconds",
            "flood_threshold",
            "flood_window_seconds",
            "mention_limit",
            "emoji_limit",
            "caps_percentage",
            "caps_min_length",
            "repeated_char_limit",
            "min_account_age_hours",
            "raid_join_threshold",
            "raid_window_seconds",
            "lockdown_duration_seconds",
            "violation_decay_hours",
        ],
        value: app_commands.Range[int, 1, 86400],
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        await self.bot.db.update_automod_config(interaction.guild.id, **{setting: int(value)})
        await interaction.followup.send(
            embed=success_embed("Threshold Updated", f"`{setting}` set to **{value}**.")
        )

    @app_commands.command(name="lockdown", description="Manually activate server-wide raid lockdown.")
    @app_commands.default_permissions(manage_channels=True)
    @app_commands.describe(reason="Reason for server lockdown")
    @app_commands.checks.cooldown(1, 10.0)
    @require_staff_level(StaffLevel.HEAD_MODERATOR, "manage_channels")
    @require_bot_permissions(manage_channels=True)
    async def lockdown(
        self, interaction: discord.Interaction, reason: Optional[str] = None
    ) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        await interaction.response.defer()
        clean_reason = sanitize_reason(reason, "Manual server lockdown activated.")
        cfg = await self.bot.db.ensure_automod_config(interaction.guild.id)
        lock_secs = int(cfg.get("lockdown_duration_seconds", 600))
        lock_until = (datetime.now(timezone.utc) + timedelta(seconds=lock_secs)).isoformat()

        await self.bot.db.create_raid_event(interaction.guild.id, 0, lock_until, clean_reason)
        locked = await self.bot.punishment_service.apply_guild_lockdown(
            interaction.guild, clean_reason
        )
        await self.bot.logging_service.log_action(
            guild=interaction.guild,
            moderator=interaction.user,
            target=interaction.user,
            action="raid_lockdown",
            reason=f"{clean_reason} ({locked} channels locked)",
            duration_seconds=lock_secs,
        )
        await interaction.followup.send(
            embed=warning_embed(
                "Server Lockdown Activated",
                f"Locked **{locked}** text channel(s) for **{format_duration(lock_secs)}**.\n"
                f"**Reason:** {clean_reason}",
            )
        )

    @app_commands.command(name="unlockdown", description="Lift an active server-wide raid lockdown.")
    @app_commands.default_permissions(manage_channels=True)
    @app_commands.describe(reason="Reason for lifting lockdown")
    @app_commands.checks.cooldown(1, 10.0)
    @require_staff_level(StaffLevel.HEAD_MODERATOR, "manage_channels")
    @require_bot_permissions(manage_channels=True)
    async def unlockdown(
        self, interaction: discord.Interaction, reason: Optional[str] = None
    ) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        await interaction.response.defer()
        clean_reason = sanitize_reason(reason, "Server lockdown lifted by staff.")
        await self.bot.db.resolve_raid_event(interaction.guild.id, resolved_by=interaction.user.id)
        unlocked = await self.bot.punishment_service.lift_guild_lockdown(
            interaction.guild, clean_reason
        )
        await self.bot.logging_service.log_action(
            guild=interaction.guild,
            moderator=interaction.user,
            target=interaction.user,
            action="raid_unlockdown",
            reason=f"{clean_reason} ({unlocked} channels restored)",
            status="resolved",
        )
        await interaction.followup.send(
            embed=success_embed(
                "Server Lockdown Lifted",
                f"Restored **{unlocked}** text channel(s).\n**Reason:** {clean_reason}",
            )
        )

    @app_commands.command(name="raidstatus", description="Check whether a raid lockdown is currently active.")
    @app_commands.default_permissions(moderate_members=True)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR)
    async def raidstatus(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        active = await self.bot.db.get_active_raid(interaction.guild.id)
        if active is None:
            await interaction.followup.send(
                embed=info_embed("Raid Status: Normal", "No active raid lockdown in this server.")
            )
            return
        await interaction.followup.send(
            embed=warning_embed(
                "Raid Status: LOCKDOWN ACTIVE",
                f"**Triggered:** `{active['triggered_at']}`\n"
                f"**Expires:** `{active.get('lockdown_until') or 'Manual'}`\n"
                f"**Details:** {active.get('details') or 'N/A'}",
            )
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AutoModCog(bot))
