"""Tests for staff role hierarchy and moderation target validation."""

import sys
from pathlib import Path
from types import SimpleNamespace

import discord

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bot"))

from utils.permissions import StaffLevel, get_staff_level, validate_moderation_target


def _make_role(role_id: int, position: int) -> SimpleNamespace:
    return SimpleNamespace(id=role_id, position=position)


def _make_member(
    member_id: int,
    guild: SimpleNamespace,
    role_ids: list[int],
    top_pos: int,
    is_admin: bool = False,
) -> SimpleNamespace:
    roles = [_make_role(rid, top_pos) for rid in role_ids]
    # Make isinstance(obj, discord.Member) unnecessary? validate_moderation_target checks isinstance(target, discord.Member)
    # So we'll use a lightweight subclass/mock or test with discord.Member spec in unit tests.
    return SimpleNamespace(
        id=member_id,
        guild=guild,
        roles=roles,
        top_role=_make_role(role_ids[-1] if role_ids else 0, top_pos),
        guild_permissions=SimpleNamespace(administrator=is_admin),
    )


def test_get_staff_level_hierarchy() -> None:
    guild = SimpleNamespace(owner_id=1)
    cfg = {
        "leader_role_id": 100,
        "head_mod_role_id": 200,
        "senior_mod_role_id": 300,
        "moderator_role_id": 400,
        "trial_mod_role_id": 500,
    }
    owner = _make_member(1, guild, [], 99)
    leader = _make_member(2, guild, [100], 50)
    trial = _make_member(3, guild, [500], 10)
    regular = _make_member(4, guild, [999], 1)

    assert get_staff_level(owner, cfg) == StaffLevel.SERVER_OWNER
    assert get_staff_level(leader, cfg) == StaffLevel.LEADER
    assert get_staff_level(trial, cfg) == StaffLevel.TRIAL_MODERATOR
    assert get_staff_level(regular, cfg) == StaffLevel.NONE


def test_validate_moderation_target_owner_and_self_protection() -> None:
    guild = SimpleNamespace(owner_id=1)
    cfg = {"leader_role_id": 100, "moderator_role_id": 400}
    actor = _make_member(2, guild, [100], 50)
    bot_member = _make_member(999, guild, [], 80)

    owner_obj = discord.Object(id=1)
    self_obj = discord.Object(id=2)
    bot_obj = discord.Object(id=999)

    assert validate_moderation_target(actor, owner_obj, guild, cfg, bot_member).allowed is False
    assert validate_moderation_target(actor, self_obj, guild, cfg, bot_member).allowed is False
    assert validate_moderation_target(actor, bot_obj, guild, cfg, bot_member).allowed is False
