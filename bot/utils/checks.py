"""Discord app_commands permission and staff hierarchy checks."""

from __future__ import annotations

from typing import Any, Callable, Optional

import discord
from discord import app_commands

from utils.permissions import STAFF_ROLE_NAMES, StaffLevel, get_staff_level


class StaffPermissionError(app_commands.CheckFailure):
    """Raised when a user lacks required staff rank or Discord permissions."""


def require_staff_level(
    min_level: StaffLevel,
    discord_perm: Optional[str] = None,
) -> Callable[[Any], Any]:
    """Check that the invoking member meets both staff rank and Discord permission."""

    async def predicate(interaction: discord.Interaction) -> bool:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            raise StaffPermissionError("This command can only be used inside a server.")

        bot = interaction.client
        db = getattr(bot, "db", None)
        if db is None:
            raise StaffPermissionError("Database service is not initialized.")

        guild_config = await db.ensure_guild_config(
            interaction.guild.id,
            getattr(bot.config, "default_role_ids", None),
        )
        user_level = get_staff_level(interaction.user, guild_config)

        if user_level < min_level:
            raise StaffPermissionError(
                f"Requires **{STAFF_ROLE_NAMES[min_level]}** rank or higher. "
                f"Your current rank: **{STAFF_ROLE_NAMES[user_level]}**."
            )

        if discord_perm is not None and interaction.user.id != interaction.guild.owner_id:
            perms = interaction.user.guild_permissions
            if not perms.administrator and not getattr(perms, discord_perm, False):
                pretty = discord_perm.replace("_", " ").title()
                raise StaffPermissionError(
                    f"You also need the Discord **{pretty}** permission to use this command."
                )

        return True

    return app_commands.check(predicate)


def require_bot_permissions(**perms: bool) -> Callable[[Any], Any]:
    """Verify the bot itself has the required guild permissions."""

    async def predicate(interaction: discord.Interaction) -> bool:
        if interaction.guild is None:
            raise StaffPermissionError("This command can only be used inside a server.")

        bot_member = interaction.guild.me
        if bot_member is None:
            raise StaffPermissionError("Unable to verify bot permissions in this server.")

        missing = [
            name.replace("_", " ").title()
            for name, needed in perms.items()
            if needed and not getattr(bot_member.guild_permissions, name, False)
        ]
        if missing:
            raise StaffPermissionError(
                f"I am missing required Discord permissions: **{', '.join(missing)}**."
            )
        return True

    return app_commands.check(predicate)
