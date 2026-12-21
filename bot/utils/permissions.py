"""Staff role hierarchy and Discord permission validation."""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import Any, Optional, Union

import discord


class StaffLevel(IntEnum):
    """Configurable staff hierarchy levels."""

    NONE = 0
    TRIAL_MODERATOR = 1
    MODERATOR = 2
    SENIOR_MODERATOR = 3
    HEAD_MODERATOR = 4
    LEADER = 5
    SERVER_OWNER = 6


STAFF_ROLE_NAMES: dict[StaffLevel, str] = {
    StaffLevel.NONE: "Member",
    StaffLevel.TRIAL_MODERATOR: "Trial Moderator",
    StaffLevel.MODERATOR: "Moderator",
    StaffLevel.SENIOR_MODERATOR: "Senior Moderator",
    StaffLevel.HEAD_MODERATOR: "Head Moderator",
    StaffLevel.LEADER: "Leader",
    StaffLevel.SERVER_OWNER: "Server Owner",
}


@dataclass(frozen=True)
class HierarchyCheckResult:
    """Outcome of a moderation target hierarchy check."""

    allowed: bool
    reason: Optional[str] = None


def get_staff_level(member: discord.Member, guild_config: dict[str, Any]) -> StaffLevel:
    """Determine a member's staff level using configured role IDs."""
    if member.id == member.guild.owner_id:
        return StaffLevel.SERVER_OWNER

    member_role_ids = {role.id for role in member.roles}

    mapping: list[tuple[str, StaffLevel]] = [
        ("leader_role_id", StaffLevel.LEADER),
        ("head_mod_role_id", StaffLevel.HEAD_MODERATOR),
        ("senior_mod_role_id", StaffLevel.SENIOR_MODERATOR),
        ("moderator_role_id", StaffLevel.MODERATOR),
        ("trial_mod_role_id", StaffLevel.TRIAL_MODERATOR),
    ]

    for key, level in mapping:
        role_id = guild_config.get(key)
        if role_id and int(role_id) in member_role_ids:
            return level

    # Fallback: match standard server hierarchy role names when role IDs are not explicitly set
    role_names = {
        str(getattr(role, "name", "")).strip().lower()
        for role in member.roles
        if getattr(role, "name", None)
    }
    name_mapping: list[tuple[set[str], StaffLevel]] = [
        ({"founder", "founders", "leader"}, StaffLevel.LEADER),
        ({"co-founder", "co-founders", "cofounder", "cofounders", "head moderator", "head mod"}, StaffLevel.HEAD_MODERATOR),
        ({"developer", "developers", "dev", "senior moderator", "senior mod"}, StaffLevel.SENIOR_MODERATOR),
        ({"team", "co-worker", "co-workers", "moderator", "mod"}, StaffLevel.MODERATOR),
        ({"trial moderator", "trial mod"}, StaffLevel.TRIAL_MODERATOR),
    ]
    for names, level in name_mapping:
        if role_names & names:
            return level

    # Fallback: Discord Administrators without an explicit role ID get Leader-level authority
    if member.guild_permissions.administrator:
        return StaffLevel.LEADER

    return StaffLevel.NONE


def validate_moderation_target(
    actor: discord.Member,
    target: Union[discord.Member, discord.User, discord.Object],
    guild: discord.Guild,
    guild_config: dict[str, Any],
    bot_member: Optional[discord.Member] = None,
) -> HierarchyCheckResult:
    """Enforce staff hierarchy, owner protection, and Discord role hierarchy."""
    target_id = target.id

    if target_id == actor.id:
        return HierarchyCheckResult(False, "You cannot perform moderation actions on yourself.")

    if bot_member is not None and target_id == bot_member.id:
        return HierarchyCheckResult(False, "You cannot perform moderation actions on the bot.")

    if target_id == guild.owner_id:
        return HierarchyCheckResult(False, "Nobody can moderate the server owner.")

    actor_level = get_staff_level(actor, guild_config)

    if isinstance(target, discord.Member):
        target_level = get_staff_level(target, guild_config)

        # Staff cannot punish members with equal or higher configured staff authority
        if actor.id != guild.owner_id and actor_level <= target_level and target_level > StaffLevel.NONE:
            return HierarchyCheckResult(
                False,
                f"You cannot moderate **{target}** because their staff rank "
                f"({STAFF_ROLE_NAMES[target_level]}) is equal to or higher than yours "
                f"({STAFF_ROLE_NAMES[actor_level]}).",
            )

        # Respect Discord's native role hierarchy
        if actor.id != guild.owner_id and target.top_role >= actor.top_role:
            return HierarchyCheckResult(
                False,
                f"You cannot moderate **{target}** because their highest Discord role "
                "is equal to or higher than yours.",
            )

        if bot_member is not None and target.top_role >= bot_member.top_role:
            return HierarchyCheckResult(
                False,
                f"I cannot moderate **{target}** because their highest Discord role "
                "is equal to or higher than mine.",
            )

    return HierarchyCheckResult(True)
