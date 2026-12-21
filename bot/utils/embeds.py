"""Embed builders and interactive Discord UI views."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Optional, Sequence

import discord

from utils.converters import format_duration

COLOR_SUCCESS = discord.Color.green()
COLOR_ERROR = discord.Color.red()
COLOR_WARNING = discord.Color.orange()
COLOR_INFO = discord.Color.blurple()
COLOR_MODLOG = discord.Color.dark_teal()


def success_embed(title: str, description: str = "") -> discord.Embed:
    return discord.Embed(
        title=f"✅ {title}",
        description=description,
        color=COLOR_SUCCESS,
        timestamp=datetime.now(timezone.utc),
    )


def error_embed(title: str, description: str = "") -> discord.Embed:
    return discord.Embed(
        title=f"❌ {title}",
        description=description,
        color=COLOR_ERROR,
        timestamp=datetime.now(timezone.utc),
    )


def warning_embed(title: str, description: str = "") -> discord.Embed:
    return discord.Embed(
        title=f"⚠️ {title}",
        description=description,
        color=COLOR_WARNING,
        timestamp=datetime.now(timezone.utc),
    )


def info_embed(title: str, description: str = "") -> discord.Embed:
    return discord.Embed(
        title=title,
        description=description,
        color=COLOR_INFO,
        timestamp=datetime.now(timezone.utc),
    )


def case_embed(case: dict[str, Any]) -> discord.Embed:
    """Build a standardized moderation case embed."""
    action_label = str(case.get("action", "unknown")).replace("_", " ").upper()
    case_num = case.get("guild_case_number", case.get("case_id", "?"))
    status = str(case.get("status", "active")).upper()

    embed = discord.Embed(
        title=f"Case #{case_num} | {action_label}",
        color=COLOR_MODLOG,
        timestamp=datetime.now(timezone.utc),
    )
    embed.add_field(
        name="Target",
        value=f"{case.get('target_name')} (`{case.get('target_id')}`)",
        inline=True,
    )
    embed.add_field(
        name="Moderator",
        value=f"{case.get('moderator_name')} (`{case.get('moderator_id')}`)",
        inline=True,
    )
    embed.add_field(name="Status", value=status, inline=True)

    duration = case.get("duration_seconds")
    if duration is not None:
        embed.add_field(name="Duration", value=format_duration(int(duration)), inline=True)

    channel_id = case.get("channel_id")
    if channel_id:
        embed.add_field(name="Channel", value=f"<#{channel_id}> (`{channel_id}`)", inline=True)

    if case.get("severity"):
        embed.add_field(name="Severity", value=str(case["severity"]).upper(), inline=True)
    if case.get("confidence") is not None:
        embed.add_field(name="Confidence", value=f"{float(case['confidence']) * 100:.0f}%", inline=True)

    embed.add_field(name="Reason", value=case.get("reason") or "No reason provided.", inline=False)
    if case.get("evidence"):
        embed.add_field(name="Evidence", value=str(case["evidence"])[:1000], inline=False)
    embed.set_footer(text=f"Recorded at {case.get('created_at', '')}")
    return embed


def dm_punishment_embed(
    guild_name: str,
    action: str,
    reason: str,
    moderator_name: str,
    duration_seconds: Optional[int] = None,
    case_number: Optional[int] = None,
    target_mention: Optional[str] = None,
    detected_content: Optional[str] = None,
    warnings_applied: Optional[int] = None,
) -> discord.Embed:
    """Build a professional moderation notice DM embed."""
    now = datetime.now(timezone.utc)
    greeting = f"Hello {target_mention}," if target_mention else "Hello,"
    embed = discord.Embed(
        title="⚠️ SERVER MODERATION NOTICE",
        description=(
            f"{greeting}\n\n"
            "Your recent activity has violated our server rules.\n"
            "Please review the server rules and avoid repeating this behaviour. "
            "Repeated violations may result in additional moderation actions."
        ),
        color=COLOR_WARNING,
        timestamp=now,
    )
    embed.add_field(name="Server", value=guild_name[:256], inline=True)
    embed.add_field(name="Action", value=action.replace("_", " ").title(), inline=True)
    embed.add_field(name="Moderator", value=moderator_name[:256], inline=True)
    embed.add_field(name="Reason", value=(reason or "No reason provided.")[:1024], inline=False)
    if detected_content:
        embed.add_field(name="Detected Content", value=detected_content[:1024], inline=False)
    if warnings_applied is not None:
        embed.add_field(name="Warnings Applied", value=str(warnings_applied), inline=True)
    if duration_seconds is not None:
        embed.add_field(name="Duration", value=format_duration(duration_seconds), inline=True)
    embed.add_field(name="Date", value=f"<t:{int(now.timestamp())}:F>", inline=True)

    footer_text = "This is an automated moderation notification."
    if case_number is not None:
        footer_text = f"Case #{case_number} | {footer_text}"
    embed.set_footer(text=footer_text)
    return embed


class ConfirmationView(discord.ui.View):
    """Interactive Confirm / Cancel view for dangerous moderation actions."""

    def __init__(self, author_id: int, timeout: float = 45.0) -> None:
        super().__init__(timeout=timeout)
        self.author_id = author_id
        self.confirmed: Optional[bool] = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "Only the moderator who initiated this command can confirm or cancel.",
                ephemeral=True,
            )
            return False
        return True

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.danger, emoji="✅")
    async def confirm_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button["ConfirmationView"]
    ) -> None:
        self.confirmed = True
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True
        await interaction.response.defer()
        self.stop()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary, emoji="✖️")
    async def cancel_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button["ConfirmationView"]
    ) -> None:
        self.confirmed = False
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True
        await interaction.response.edit_message(
            embed=warning_embed("Action Cancelled", "No changes were made."),
            view=self,
        )
        self.stop()


class PaginationView(discord.ui.View):
    """Reusable button paginator for embeds built from item slices."""

    def __init__(
        self,
        author_id: int,
        items: Sequence[Any],
        page_size: int,
        embed_builder: Callable[[Sequence[Any], int, int], discord.Embed],
        timeout: float = 120.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.author_id = author_id
        self.items = list(items)
        self.page_size = max(1, page_size)
        self.embed_builder = embed_builder
        self.current_page = 0
        self.total_pages = max(1, (len(self.items) + self.page_size - 1) // self.page_size)
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        self.first_btn.disabled = self.current_page == 0
        self.prev_btn.disabled = self.current_page == 0
        self.next_btn.disabled = self.current_page >= self.total_pages - 1
        self.last_btn.disabled = self.current_page >= self.total_pages - 1

    def build_current_embed(self) -> discord.Embed:
        start = self.current_page * self.page_size
        end = start + self.page_size
        return self.embed_builder(self.items[start:end], self.current_page + 1, self.total_pages)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "Only the user who requested this list can navigate pages.",
                ephemeral=True,
            )
            return False
        return True

    async def _update(self, interaction: discord.Interaction) -> None:
        self._sync_buttons()
        await interaction.response.edit_message(embed=self.build_current_embed(), view=self)

    @discord.ui.button(label="⏮", style=discord.ButtonStyle.secondary)
    async def first_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button["PaginationView"]
    ) -> None:
        self.current_page = 0
        await self._update(interaction)

    @discord.ui.button(label="◀", style=discord.ButtonStyle.primary)
    async def prev_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button["PaginationView"]
    ) -> None:
        self.current_page = max(0, self.current_page - 1)
        await self._update(interaction)

    @discord.ui.button(label="▶", style=discord.ButtonStyle.primary)
    async def next_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button["PaginationView"]
    ) -> None:
        self.current_page = min(self.total_pages - 1, self.current_page + 1)
        await self._update(interaction)

    @discord.ui.button(label="⏭", style=discord.ButtonStyle.secondary)
    async def last_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button["PaginationView"]
    ) -> None:
        self.current_page = self.total_pages - 1
        await self._update(interaction)
