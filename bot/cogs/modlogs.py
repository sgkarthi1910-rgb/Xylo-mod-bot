"""Central interactive /modlogs command group for all server audit & activity logs."""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional

import discord
from discord import app_commands
from discord.ext import commands

from services.audit_service import AuditService
from utils.checks import require_staff_level
from utils.converters import parse_user_ids
from utils.embeds import PaginationView, case_embed, error_embed, info_embed, success_embed
from utils.permissions import StaffLevel, get_staff_level

CATEGORY_CHOICES = Literal[
    "all",
    "messages",
    "members",
    "roles",
    "channels",
    "server",
    "voice",
    "invites",
    "moderation",
    "security",
    "automod",
]

CATEGORY_LABELS: dict[str, str] = {
    "all": "All Activity",
    "messages": "Messages",
    "members": "Members",
    "roles": "Roles",
    "channels": "Channels",
    "server": "Server Settings",
    "voice": "Voice",
    "invites": "Invites",
    "moderation": "Moderation",
    "security": "Security",
    "automod": "AutoMod",
}

TOGGLEABLE_CATEGORIES = Literal[
    "messages",
    "members",
    "roles",
    "channels",
    "server",
    "voice",
    "invites",
    "moderation",
    "security",
    "automod",
]


def _format_log_entry(row: dict[str, Any]) -> str:
    actor = f"<@{row['actor_id']}>" if row.get("actor_id") else "System/Unknown"
    target = f" → <@{row['target_id']}>" if row.get("target_id") else ""
    chan = f" in <#{row['channel_id']}>" if row.get("channel_id") else ""
    msg = f" (Msg `{row['message_id']}`)" if row.get("message_id") else ""
    ts = str(row.get("event_timestamp", ""))[:19].replace("T", " ")

    lines = [
        f"**#{row['log_id']}** `[{row['category'].upper()}]` **{row['event_type']}** — {actor}{target}{chan}{msg} (`{ts}Z`)"
    ]
    if row.get("before_state"):
        lines.append(f"↳ **BEFORE:** {str(row['before_state'])[:120]}")
    if row.get("after_state"):
        lines.append(f"↳ **AFTER:** {str(row['after_state'])[:120]}")
    if row.get("audit_log_id"):
        lines.append(f"↳ **Audit ID:** `{row['audit_log_id']}`")
    return "\n".join(lines)


class ModLogsInteractiveView(discord.ui.View):
    """Interactive category selector + pagination for /modlogs view."""

    def __init__(self, bot: commands.Bot, guild_id: int, author_id: int, initial_category: str = "all") -> None:
        super().__init__(timeout=180.0)
        self.bot = bot
        self.guild_id = guild_id
        self.author_id = author_id
        self.category = initial_category
        self.rows: list[dict[str, Any]] = []
        self.page = 0
        self.page_size = 5

        options = [
            discord.SelectOption(label=label, value=key, default=(key == initial_category))
            for key, label in CATEGORY_LABELS.items()
        ]
        self.category_select = discord.ui.Select(
            placeholder="Filter by activity category...",
            options=options,
            row=0,
        )
        self.category_select.callback = self._on_select
        self.add_item(self.category_select)

    async def load(self) -> None:
        self.rows = await self.bot.db.query_activity_logs(
            self.guild_id, category=self.category, limit=150
        )
        self.page = 0
        self._sync_buttons()

    def _total_pages(self) -> int:
        return max(1, (len(self.rows) + self.page_size - 1) // self.page_size)

    def _sync_buttons(self) -> None:
        total = self._total_pages()
        self.prev_btn.disabled = self.page <= 0
        self.next_btn.disabled = self.page >= total - 1

    def build_embed(self) -> discord.Embed:
        label = CATEGORY_LABELS.get(self.category, self.category)
        if not self.rows:
            return info_embed(f"Server Activity Logs — {label}", "No matching activity logs found.")
        start = self.page * self.page_size
        slice_rows = self.rows[start : start + self.page_size]
        desc = "\n\n".join(_format_log_entry(r) for r in slice_rows)
        embed = info_embed(f"Server Activity Logs — {label} ({len(self.rows)})", desc)
        embed.set_footer(text=f"Page {self.page + 1}/{self._total_pages()}")
        return embed

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "Only the staff member who opened this log viewer can interact with it.",
                ephemeral=True,
            )
            return False
        return True

    async def _on_select(self, interaction: discord.Interaction) -> None:
        self.category = self.category_select.values[0]
        for opt in self.category_select.options:
            opt.default = opt.value == self.category
        await self.load()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(label="◀ Previous", style=discord.ButtonStyle.primary, row=1)
    async def prev_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button["ModLogsInteractiveView"]
    ) -> None:
        self.page = max(0, self.page - 1)
        self._sync_buttons()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(label="Next ▶", style=discord.ButtonStyle.primary, row=1)
    async def next_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button["ModLogsInteractiveView"]
    ) -> None:
        self.page = min(self._total_pages() - 1, self.page + 1)
        self._sync_buttons()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)


class ModLogsCog(commands.Cog, name="Activity & Audit ModLogs"):
    """Central /modlogs interface for querying, filtering, and exporting all server logs."""

    modlogs_group = app_commands.Group(
        name="modlogs",
        description="Browse, filter, search, and export all server activity & moderation logs.",
        default_permissions=discord.Permissions(moderate_members=True),
    )

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def _send_paginated(
        self, interaction: discord.Interaction, title: str, rows: list[dict[str, Any]]
    ) -> None:
        if not rows:
            await interaction.followup.send(embed=info_embed(title, "No matching logs found."))
            return

        def build_page(items: list[dict[str, Any]], page: int, total: int) -> discord.Embed:
            embed = info_embed(
                f"{title} ({len(rows)} results)",
                "\n\n".join(_format_log_entry(r) for r in items),
            )
            embed.set_footer(text=f"Page {page}/{total}")
            return embed

        view = PaginationView(interaction.user.id, rows, page_size=5, embed_builder=build_page)
        await interaction.followup.send(embed=view.build_current_embed(), view=view)

    @modlogs_group.command(name="view", description="Open the interactive server activity log browser.")
    @app_commands.describe(category="Initial category filter")
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR)
    async def view(
        self, interaction: discord.Interaction, category: CATEGORY_CHOICES = "all"
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        view = ModLogsInteractiveView(self.bot, interaction.guild.id, interaction.user.id, category)
        await view.load()
        await interaction.followup.send(embed=view.build_embed(), view=view)

    @modlogs_group.command(name="user", description="Filter activity logs by a user or user ID.")
    @app_commands.describe(user="Member or user ID to inspect", category="Optional category filter")
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR)
    async def user(
        self,
        interaction: discord.Interaction,
        user: discord.User,
        category: CATEGORY_CHOICES = "all",
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        rows = await self.bot.db.query_activity_logs(
            interaction.guild.id, category=category, user_id=user.id, limit=150
        )
        await self._send_paginated(interaction, f"Activity Logs — {user}", rows)

    @modlogs_group.command(
        name="channel",
        description="Set the centralized server logging channel, or filter logs by channel.",
    )
    @app_commands.describe(
        channel="Target logging channel (or channel to filter)",
        action="Set as centralized log destination (default) or filter existing logs",
        category="Optional category filter (when action is 'filter')",
    )
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR)
    async def channel(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        action: Literal["set", "filter"] = "set",
        category: CATEGORY_CHOICES = "all",
    ) -> None:
        assert interaction.guild is not None
        assert isinstance(interaction.user, discord.Member)

        if action == "set":
            guild_cfg = await self.bot.db.ensure_guild_config(interaction.guild.id)
            level = get_staff_level(interaction.user, guild_cfg)
            if level < StaffLevel.LEADER and not interaction.user.guild_permissions.administrator:
                await interaction.response.send_message(
                    embed=error_embed(
                        "Access Denied",
                        "Only server Administrators or Leaders can configure the centralized logging channel.",
                    ),
                    ephemeral=True,
                )
                return

            await interaction.response.defer(ephemeral=True)
            me = interaction.guild.me
            perms = channel.permissions_for(me) if me else None
            if perms and (not perms.send_messages or not perms.embed_links):
                await interaction.followup.send(
                    embed=error_embed(
                        "Missing Channel Permissions",
                        f"I need **Send Messages** and **Embed Links** permissions in {channel.mention}.",
                    ),
                    ephemeral=True,
                )
                return

            await self.bot.db.update_guild_config(
                interaction.guild.id, mod_log_channel_id=channel.id
            )
            await interaction.followup.send(
                embed=success_embed(
                    "Centralized Logging Channel Set",
                    f"All server-wide activity, moderation, member, role, channel, and voice logs will now be sent to {channel.mention}.",
                ),
                ephemeral=True,
            )
            return

        await interaction.response.defer()
        rows = await self.bot.db.query_activity_logs(
            interaction.guild.id, category=category, channel_id=channel.id, limit=150
        )
        await self._send_paginated(interaction, f"Activity Logs — #{channel.name}", rows)

    @modlogs_group.command(name="category", description="Filter activity logs by category.")
    @app_commands.describe(category="Event category")
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR)
    async def category(
        self, interaction: discord.Interaction, category: CATEGORY_CHOICES
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        rows = await self.bot.db.query_activity_logs(
            interaction.guild.id, category=category, limit=150
        )
        await self._send_paginated(
            interaction, f"Activity Logs — {CATEGORY_LABELS.get(category, category)}", rows
        )

    @modlogs_group.command(name="date", description="Filter activity logs by UTC date range (YYYY-MM-DD).")
    @app_commands.describe(
        start_date="Start date (YYYY-MM-DD)",
        end_date="End date (YYYY-MM-DD, optional)",
        category="Optional category filter",
    )
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR)
    async def date(
        self,
        interaction: discord.Interaction,
        start_date: str,
        end_date: Optional[str] = None,
        category: CATEGORY_CHOICES = "all",
    ) -> None:
        assert interaction.guild is not None
        try:
            start_dt = datetime.strptime(start_date.strip(), "%Y-%m-%d").replace(tzinfo=timezone.utc)
            end_dt = (
                datetime.strptime(end_date.strip(), "%Y-%m-%d").replace(
                    hour=23, minute=59, second=59, tzinfo=timezone.utc
                )
                if end_date
                else start_dt.replace(hour=23, minute=59, second=59)
            )
        except ValueError:
            await interaction.response.send_message(
                embed=error_embed("Invalid Date", "Use `YYYY-MM-DD` format (e.g. `2026-12-19`)."),
                ephemeral=True,
            )
            return

        await interaction.response.defer()
        rows = await self.bot.db.query_activity_logs(
            interaction.guild.id,
            category=category,
            date_from=start_dt.isoformat(),
            date_to=end_dt.isoformat(),
            limit=200,
        )
        await self._send_paginated(
            interaction, f"Activity Logs — {start_date} to {end_date or start_date}", rows
        )

    @modlogs_group.command(name="search", description="Search logs by User ID, Message ID, action type, or keyword.")
    @app_commands.describe(query="User ID, Message ID, action type, or text keyword")
    @app_commands.checks.cooldown(1, 3.0)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR)
    async def search(self, interaction: discord.Interaction, query: str) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        cleaned = query.strip()
        ids = parse_user_ids(cleaned, max_ids=1)

        if ids and cleaned.isdigit():
            uid = ids[0]
            rows_user = await self.bot.db.query_activity_logs(
                interaction.guild.id, user_id=uid, limit=100
            )
            rows_msg = await self.bot.db.query_activity_logs(
                interaction.guild.id, message_id=uid, limit=100
            )
            seen = {r["log_id"]: r for r in rows_user + rows_msg}
            rows = sorted(seen.values(), key=lambda r: r["log_id"], reverse=True)
        else:
            rows = await self.bot.db.query_activity_logs(
                interaction.guild.id, search_text=cleaned, limit=150
            )

        await self._send_paginated(interaction, f"Search Logs — `{cleaned}`", rows)

    @modlogs_group.command(name="case", description="Inspect a specific moderation case by Case ID.")
    @app_commands.describe(case_id="Server moderation case number")
    @app_commands.checks.cooldown(1, 2.0)
    @require_staff_level(StaffLevel.TRIAL_MODERATOR)
    async def case(self, interaction: discord.Interaction, case_id: int) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        record = await self.bot.db.get_case(interaction.guild.id, case_id)
        if record is None:
            await interaction.followup.send(
                embed=error_embed("Case Not Found", f"Case `#{case_id}` does not exist.")
            )
            return
        await interaction.followup.send(embed=case_embed(record))

    @modlogs_group.command(name="export", description="Export server activity logs to a downloadable CSV file.")
    @app_commands.describe(
        category="Category to export",
        user="Optional user filter",
        limit="Maximum rows to export (up to 1000)",
    )
    @app_commands.checks.cooldown(1, 10.0)
    @require_staff_level(StaffLevel.MODERATOR)
    async def export(
        self,
        interaction: discord.Interaction,
        category: CATEGORY_CHOICES = "all",
        user: Optional[discord.User] = None,
        limit: app_commands.Range[int, 1, 1000] = 500,
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        rows = await self.bot.db.query_activity_logs(
            interaction.guild.id,
            category=category,
            user_id=user.id if user else None,
            limit=int(limit),
        )
        if not rows:
            await interaction.followup.send(
                embed=info_embed("Export Empty", "No matching logs to export."),
                ephemeral=True,
            )
            return

        buf = io.StringIO()
        fieldnames = [
            "log_id",
            "guild_id",
            "category",
            "event_type",
            "actor_id",
            "target_id",
            "channel_id",
            "message_id",
            "before_state",
            "after_state",
            "event_timestamp",
            "audit_log_id",
            "evidence_metadata",
        ]
        writer = csv.DictWriter(buf, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)

        data = io.BytesIO(buf.getvalue().encode("utf-8"))
        filename = f"modlogs_{interaction.guild.id}_{category}.csv"
        await interaction.followup.send(
            embed=success_embed("Logs Exported", f"Exported **{len(rows)}** log record(s) to `{filename}`."),
            file=discord.File(fp=data, filename=filename),
            ephemeral=True,
        )

    @modlogs_group.command(name="backup", description="Create an immediate SQLite database backup.")
    @require_staff_level(StaffLevel.LEADER)
    async def backup(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        backup_path = Path(self.bot.config.database_path).parent / "backups" / f"moderation_{ts}.db"
        await self.bot.db.backup_database(backup_path)
        await interaction.followup.send(
            embed=success_embed("Database Backup Created", f"Saved backup to `{backup_path.name}`."),
            ephemeral=True,
        )

    @modlogs_group.command(name="retention", description="Set how many days activity logs are retained (0 = forever).")
    @app_commands.describe(days="Retention period in days (0 to keep forever, or 7-3650)")
    @require_staff_level(StaffLevel.LEADER)
    async def retention(
        self, interaction: discord.Interaction, days: app_commands.Range[int, 0, 3650]
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        await self.bot.db.update_guild_config(interaction.guild.id, log_retention_days=int(days))
        msg = "Activity logs will be kept **forever**." if days == 0 else f"Activity logs will be retained for **{days} days**."
        await interaction.followup.send(embed=success_embed("Retention Policy Updated", msg), ephemeral=True)

    @modlogs_group.command(name="toggle", description="Enable or disable an individual server logging category.")
    @app_commands.describe(category="Event category to toggle", enabled="True to enable, False to disable")
    @require_staff_level(StaffLevel.LEADER)
    async def toggle(
        self,
        interaction: discord.Interaction,
        category: TOGGLEABLE_CATEGORIES,
        enabled: bool,
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        cfg = await self.bot.db.ensure_guild_config(interaction.guild.id)
        cat_cfg = AuditService.parse_category_config(cfg.get("log_categories_config"))
        cat_cfg[category] = enabled
        await self.bot.db.update_guild_config(
            interaction.guild.id, log_categories_config=json.dumps(cat_cfg)
        )
        state = "Enabled" if enabled else "Disabled"
        await interaction.followup.send(
            embed=success_embed(
                "Logging Category Updated",
                f"Category **{CATEGORY_LABELS.get(category, category)}** (`{category}`) is now **{state}**.",
            ),
            ephemeral=True,
        )

    @modlogs_group.command(name="status", description="Display current logging configuration, categories, and storage stats.")
    @require_staff_level(StaffLevel.MODERATOR)
    async def status(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        cfg = await self.bot.db.ensure_guild_config(interaction.guild.id)
        cat_cfg = AuditService.parse_category_config(cfg.get("log_categories_config"))
        stats = await self.bot.db.get_activity_log_stats(interaction.guild.id)

        dest_id = cfg.get("mod_log_channel_id")
        dest_str = f"<#{dest_id}> (`{dest_id}`)" if dest_id else "Not configured (use `/modlogs channel`)"
        ret_days = int(cfg.get("log_retention_days", 90))
        ret_str = "Forever" if ret_days == 0 else f"{ret_days} days"

        cat_lines = [
            f"{'✅' if on else '❌'} **{CATEGORY_LABELS.get(k, k)}** (`{k}`)"
            for k, on in cat_cfg.items()
        ]
        embed = info_embed(f"Server Logging Status — {interaction.guild.name}")
        embed.add_field(name="Central Log Channel", value=dest_str, inline=False)
        embed.add_field(name="Retention Policy", value=ret_str, inline=True)
        embed.add_field(
            name="Storage & Queue",
            value=(
                f"Total Logs: **{stats['total_logs']}**\n"
                f"Delivered: **{stats['delivered_logs']}**\n"
                f"Message Snapshots: **{stats['cached_snapshots']}**\n"
                f"Pending Queue: **{self.bot.audit_service._delivery_queue.qsize()}**"
            ),
            inline=True,
        )
        embed.add_field(name="Event Categories", value="\n".join(cat_lines), inline=False)
        await interaction.followup.send(embed=embed, ephemeral=True)

    @modlogs_group.command(name="test", description="Send a test log embed to the configured logging channel.")
    @require_staff_level(StaffLevel.LEADER)
    async def test_channel(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        cfg = await self.bot.db.ensure_guild_config(interaction.guild.id)
        dest_id = cfg.get("mod_log_channel_id")
        if not dest_id:
            await interaction.followup.send(
                embed=error_embed(
                    "No Logging Channel Configured",
                    "Set a channel first with `/modlogs channel channel:#server-logs`.",
                ),
                ephemeral=True,
            )
            return

        channel = interaction.guild.get_channel(int(dest_id))
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            await interaction.followup.send(
                embed=error_embed(
                    "Channel Unavailable",
                    f"Configured channel `{dest_id}` could not be found or is not a text channel.",
                ),
                ephemeral=True,
            )
            return

        test_embed = AuditService.build_activity_embed(
            guild=interaction.guild,
            category="server",
            event_type="logging_test",
            title="Server Logging Test",
            actor_id=interaction.user.id,
            channel_id=channel.id,
            after_state="Centralized server activity logging is active and delivering embeds.",
        )
        try:
            await channel.send(embed=test_embed)
            await interaction.followup.send(
                embed=success_embed("Test Log Delivered", f"Successfully sent test embed to {channel.mention}."),
                ephemeral=True,
            )
        except discord.HTTPException as exc:
            await interaction.followup.send(
                embed=error_embed("Delivery Failed", f"Failed to send test embed to {channel.mention}: `{exc}`"),
                ephemeral=True,
            )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ModLogsCog(bot))
