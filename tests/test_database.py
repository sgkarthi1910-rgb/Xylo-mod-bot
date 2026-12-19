"""Tests for asynchronous SQLite database operations."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bot"))

from database import Database


@pytest.mark.asyncio
async def test_database_cases_warnings_and_punishments(tmp_path: Path) -> None:
    db = Database(tmp_path / "test_mod.db")
    await db.connect()
    try:
        guild_id = 1001
        cfg = await db.ensure_guild_config(guild_id)
        assert cfg["guild_id"] == guild_id

        await db.update_guild_config(guild_id, mod_log_channel_id=999, dm_notifications=0)
        updated_cfg = await db.ensure_guild_config(guild_id)
        assert updated_cfg["mod_log_channel_id"] == 999
        assert updated_cfg["dm_notifications"] == 0

        case1 = await db.create_case(
            guild_id=guild_id,
            moderator_id=10,
            moderator_name="Mod#0001",
            target_id=20,
            target_name="Target#0002",
            action="warn",
            reason="Spamming",
        )
        case2 = await db.create_case(
            guild_id=guild_id,
            moderator_id=10,
            moderator_name="Mod#0001",
            target_id=20,
            target_name="Target#0002",
            action="timeout",
            reason="Continued spamming",
            duration_seconds=600,
        )
        assert case1["guild_case_number"] == 1
        assert case2["guild_case_number"] == 2

        await db.update_case_reason(guild_id, 1, "Updated reason")
        fetched = await db.get_case(guild_id, 1)
        assert fetched is not None
        assert fetched["reason"] == "Updated reason"

        warn = await db.add_warning(guild_id, 20, 10, "Mod#0001", "First warning", case_id=1)
        active = await db.get_warnings(guild_id, 20, active_only=True)
        assert len(active) == 1
        await db.edit_warning(guild_id, int(warn["warn_id"]), "Edited warning")
        edited = await db.get_warning(guild_id, int(warn["warn_id"]))
        assert edited is not None and edited["reason"] == "Edited warning"

        cleared = await db.clear_warnings(guild_id, 20)
        assert cleared == 1
        assert len(await db.get_warnings(guild_id, 20, active_only=True)) == 0
        assert len(await db.get_warnings(guild_id, 20, active_only=False)) == 1

        # Active punishment deduplication
        await db.add_active_punishment(guild_id, 20, "tempban", "2020-01-01T00:00:00+00:00", case_id=2)
        assert await db.has_active_punishment(guild_id, 20, "tempban") is True
        due = await db.get_due_punishments("2025-01-01T00:00:00+00:00")
        assert len(due) == 1
    finally:
        await db.close()
