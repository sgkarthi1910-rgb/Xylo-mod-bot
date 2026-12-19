"""Asynchronous SQLite database manager using aiosqlite."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import aiosqlite

SCHEMA_PATH = Path(__file__).resolve().parent / "database" / "schema.sql"

DEFAULT_ESCALATION_RULES: list[tuple[int, str, Optional[int]]] = [
    (1, "warn", None),
    (2, "timeout", 600),       # 10 minutes
    (3, "timeout", 3600),      # 1 hour
    (4, "timeout", 86400),     # 24 hours
    (5, "kick", None),
    (6, "ban", None),
]


def utc_now_iso() -> str:
    """Return current UTC time as ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


class Database:
    """Async SQLite wrapper with parameterized queries and connection management."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self._conn: Optional[aiosqlite.Connection] = None
        self._lock = asyncio.Lock()

    async def connect(self) -> None:
        """Open connection and initialize schema."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.db_path)
        self._conn.row_factory = aiosqlite.Row
        schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
        await self._conn.executescript(schema_sql)
        await self._conn.commit()

    async def close(self) -> None:
        """Close the database connection."""
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected. Call connect() first.")
        return self._conn

    async def execute(self, query: str, params: tuple[Any, ...] = ()) -> int:
        """Execute a write query and return lastrowid."""
        async with self._lock:
            cursor = await self.conn.execute(query, params)
            await self.conn.commit()
            return cursor.lastrowid or 0

    async def fetchone(
        self, query: str, params: tuple[Any, ...] = ()
    ) -> Optional[dict[str, Any]]:
        """Fetch a single row as a dictionary."""
        cursor = await self.conn.execute(query, params)
        row = await cursor.fetchone()
        return dict(row) if row is not None else None

    async def fetchall(
        self, query: str, params: tuple[Any, ...] = ()
    ) -> list[dict[str, Any]]:
        """Fetch all matching rows as a list of dictionaries."""
        cursor = await self.conn.execute(query, params)
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Guild & AutoMod Config Helpers
    # ------------------------------------------------------------------

    async def ensure_guild_config(
        self,
        guild_id: int,
        default_roles: Optional[dict[str, Optional[int]]] = None,
    ) -> dict[str, Any]:
        """Return guild_configs row, creating defaults if missing."""
        existing = await self.fetchone(
            "SELECT * FROM guild_configs WHERE guild_id = ?", (guild_id,)
        )
        if existing is not None:
            return existing

        now = utc_now_iso()
        roles = default_roles or {}
        await self.execute(
            """
            INSERT INTO guild_configs (
                guild_id, leader_role_id, head_mod_role_id, senior_mod_role_id,
                moderator_role_id, trial_mod_role_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                guild_id,
                roles.get("leader_role_id"),
                roles.get("head_mod_role_id"),
                roles.get("senior_mod_role_id"),
                roles.get("moderator_role_id"),
                roles.get("trial_mod_role_id"),
                now,
                now,
            ),
        )
        return await self.fetchone(
            "SELECT * FROM guild_configs WHERE guild_id = ?", (guild_id,)
        ) or {}

    async def update_guild_config(self, guild_id: int, **fields: Any) -> dict[str, Any]:
        """Update allowed columns on guild_configs."""
        allowed = {
            "mod_log_channel_id",
            "automod_log_channel_id",
            "mute_role_id",
            "leader_role_id",
            "head_mod_role_id",
            "senior_mod_role_id",
            "moderator_role_id",
            "trial_mod_role_id",
            "dm_notifications",
            "allow_auto_ban",
            "allow_auto_kick",
        }
        filtered = {k: v for k, v in fields.items() if k in allowed}
        await self.ensure_guild_config(guild_id)
        if not filtered:
            return await self.ensure_guild_config(guild_id)

        filtered["updated_at"] = utc_now_iso()
        assignments = ", ".join(f"{col} = ?" for col in filtered)
        values = tuple(filtered.values()) + (guild_id,)
        await self.execute(
            f"UPDATE guild_configs SET {assignments} WHERE guild_id = ?",
            values,
        )
        return await self.ensure_guild_config(guild_id)

    async def ensure_automod_config(self, guild_id: int) -> dict[str, Any]:
        """Return automod_configs row with decoded JSON lists."""
        existing = await self.fetchone(
            "SELECT * FROM automod_configs WHERE guild_id = ?", (guild_id,)
        )
        if existing is None:
            await self.execute(
                "INSERT INTO automod_configs (guild_id) VALUES (?)", (guild_id,)
            )
            existing = await self.fetchone(
                "SELECT * FROM automod_configs WHERE guild_id = ?", (guild_id,)
            )
        assert existing is not None
        for list_col in (
            "bad_words_list",
            "allowed_domains",
            "ignored_channels",
            "ignored_roles",
        ):
            try:
                existing[list_col] = json.loads(existing[list_col] or "[]")
            except (TypeError, json.JSONDecodeError):
                existing[list_col] = []
        return existing

    async def update_automod_config(self, guild_id: int, **fields: Any) -> dict[str, Any]:
        """Update allowed columns on automod_configs."""
        allowed = {
            "enabled",
            "anti_spam",
            "anti_flood",
            "duplicate_detection",
            "mention_spam",
            "emoji_spam",
            "suspicious_links",
            "invite_links",
            "bad_words",
            "excessive_caps",
            "repeated_chars",
            "new_account_protection",
            "raid_detection",
            "auto_escalation",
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
            "bad_words_list",
            "allowed_domains",
            "ignored_channels",
            "ignored_roles",
        }
        await self.ensure_automod_config(guild_id)
        filtered: dict[str, Any] = {}
        for k, v in fields.items():
            if k not in allowed:
                continue
            if k in {"bad_words_list", "allowed_domains", "ignored_channels", "ignored_roles"}:
                filtered[k] = json.dumps(v)
            else:
                filtered[k] = v

        if filtered:
            assignments = ", ".join(f"{col} = ?" for col in filtered)
            values = tuple(filtered.values()) + (guild_id,)
            await self.execute(
                f"UPDATE automod_configs SET {assignments} WHERE guild_id = ?",
                values,
            )
        return await self.ensure_automod_config(guild_id)

    async def ensure_escalation_rules(self, guild_id: int) -> list[dict[str, Any]]:
        """Return escalation rules for a guild, seeding defaults if empty."""
        rules = await self.fetchall(
            "SELECT * FROM punishment_escalation_rules WHERE guild_id = ? ORDER BY violation_count ASC",
            (guild_id,),
        )
        if not rules:
            async with self._lock:
                for count, action, duration in DEFAULT_ESCALATION_RULES:
                    await self.conn.execute(
                        """
                        INSERT OR IGNORE INTO punishment_escalation_rules
                        (guild_id, violation_count, action, duration_seconds)
                        VALUES (?, ?, ?, ?)
                        """,
                        (guild_id, count, action, duration),
                    )
                await self.conn.commit()
            rules = await self.fetchall(
                "SELECT * FROM punishment_escalation_rules WHERE guild_id = ? ORDER BY violation_count ASC",
                (guild_id,),
            )
        return rules

    async def set_escalation_rule(
        self,
        guild_id: int,
        violation_count: int,
        action: str,
        duration_seconds: Optional[int] = None,
    ) -> None:
        """Insert or update an escalation threshold rule."""
        await self.execute(
            """
            INSERT INTO punishment_escalation_rules
            (guild_id, violation_count, action, duration_seconds)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(guild_id, violation_count) DO UPDATE SET
                action = excluded.action,
                duration_seconds = excluded.duration_seconds
            """,
            (guild_id, violation_count, action, duration_seconds),
        )

    # ------------------------------------------------------------------
    # Moderation Cases
    # ------------------------------------------------------------------

    async def create_case(
        self,
        guild_id: int,
        moderator_id: int,
        moderator_name: str,
        target_id: int,
        target_name: str,
        action: str,
        reason: str,
        duration_seconds: Optional[int] = None,
        channel_id: Optional[int] = None,
        status: str = "active",
    ) -> dict[str, Any]:
        """Atomically allocate a per-guild case number and insert a case."""
        now = utc_now_iso()
        async with self._lock:
            cursor = await self.conn.execute(
                "SELECT COALESCE(MAX(guild_case_number), 0) + 1 AS next_num FROM moderation_cases WHERE guild_id = ?",
                (guild_id,),
            )
            row = await cursor.fetchone()
            next_num = int(row["next_num"]) if row else 1
            await self.conn.execute(
                """
                INSERT INTO moderation_cases (
                    guild_id, guild_case_number, moderator_id, moderator_name,
                    target_id, target_name, action, reason, duration_seconds,
                    channel_id, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    guild_id,
                    next_num,
                    moderator_id,
                    moderator_name,
                    target_id,
                    target_name,
                    action,
                    reason,
                    duration_seconds,
                    channel_id,
                    status,
                    now,
                    now,
                ),
            )
            await self.conn.commit()

        case = await self.fetchone(
            "SELECT * FROM moderation_cases WHERE guild_id = ? AND guild_case_number = ?",
            (guild_id, next_num),
        )
        assert case is not None
        return case

    async def get_case(self, guild_id: int, guild_case_number: int) -> Optional[dict[str, Any]]:
        return await self.fetchone(
            "SELECT * FROM moderation_cases WHERE guild_id = ? AND guild_case_number = ?",
            (guild_id, guild_case_number),
        )

    async def update_case_reason(
        self, guild_id: int, guild_case_number: int, new_reason: str
    ) -> Optional[dict[str, Any]]:
        await self.execute(
            "UPDATE moderation_cases SET reason = ?, updated_at = ? WHERE guild_id = ? AND guild_case_number = ?",
            (new_reason, utc_now_iso(), guild_id, guild_case_number),
        )
        return await self.get_case(guild_id, guild_case_number)

    async def update_case_status(
        self, guild_id: int, guild_case_number: int, status: str
    ) -> None:
        await self.execute(
            "UPDATE moderation_cases SET status = ?, updated_at = ? WHERE guild_id = ? AND guild_case_number = ?",
            (status, utc_now_iso(), guild_id, guild_case_number),
        )

    async def set_case_log_message(
        self, guild_id: int, guild_case_number: int, log_message_id: int
    ) -> None:
        await self.execute(
            "UPDATE moderation_cases SET log_message_id = ?, updated_at = ? WHERE guild_id = ? AND guild_case_number = ?",
            (log_message_id, utc_now_iso(), guild_id, guild_case_number),
        )

    async def get_user_cases(
        self, guild_id: int, user_id: int, limit: int = 50
    ) -> list[dict[str, Any]]:
        return await self.fetchall(
            """
            SELECT * FROM moderation_cases
            WHERE guild_id = ? AND target_id = ?
            ORDER BY guild_case_number DESC
            LIMIT ?
            """,
            (guild_id, user_id, limit),
        )

    async def get_guild_cases(
        self, guild_id: int, limit: int = 50
    ) -> list[dict[str, Any]]:
        return await self.fetchall(
            """
            SELECT * FROM moderation_cases
            WHERE guild_id = ?
            ORDER BY guild_case_number DESC
            LIMIT ?
            """,
            (guild_id, limit),
        )

    # ------------------------------------------------------------------
    # Warnings
    # ------------------------------------------------------------------

    async def add_warning(
        self,
        guild_id: int,
        user_id: int,
        moderator_id: int,
        moderator_name: str,
        reason: str,
        case_id: Optional[int] = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        warn_id = await self.execute(
            """
            INSERT INTO warnings (
                guild_id, user_id, moderator_id, moderator_name,
                reason, case_id, active, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
            """,
            (guild_id, user_id, moderator_id, moderator_name, reason, case_id, now, now),
        )
        row = await self.fetchone("SELECT * FROM warnings WHERE warn_id = ?", (warn_id,))
        assert row is not None
        return row

    async def get_warning(self, guild_id: int, warn_id: int) -> Optional[dict[str, Any]]:
        return await self.fetchone(
            "SELECT * FROM warnings WHERE guild_id = ? AND warn_id = ?",
            (guild_id, warn_id),
        )

    async def get_warnings(
        self, guild_id: int, user_id: int, active_only: bool = True
    ) -> list[dict[str, Any]]:
        if active_only:
            return await self.fetchall(
                "SELECT * FROM warnings WHERE guild_id = ? AND user_id = ? AND active = 1 ORDER BY warn_id DESC",
                (guild_id, user_id),
            )
        return await self.fetchall(
            "SELECT * FROM warnings WHERE guild_id = ? AND user_id = ? ORDER BY warn_id DESC",
            (guild_id, user_id),
        )

    async def deactivate_warning(self, guild_id: int, warn_id: int) -> Optional[dict[str, Any]]:
        await self.execute(
            "UPDATE warnings SET active = 0, updated_at = ? WHERE guild_id = ? AND warn_id = ?",
            (utc_now_iso(), guild_id, warn_id),
        )
        return await self.get_warning(guild_id, warn_id)

    async def edit_warning(
        self, guild_id: int, warn_id: int, new_reason: str
    ) -> Optional[dict[str, Any]]:
        await self.execute(
            "UPDATE warnings SET reason = ?, updated_at = ? WHERE guild_id = ? AND warn_id = ?",
            (new_reason, utc_now_iso(), guild_id, warn_id),
        )
        return await self.get_warning(guild_id, warn_id)

    async def clear_warnings(self, guild_id: int, user_id: int) -> int:
        async with self._lock:
            cursor = await self.conn.execute(
                "UPDATE warnings SET active = 0, updated_at = ? WHERE guild_id = ? AND user_id = ? AND active = 1",
                (utc_now_iso(), guild_id, user_id),
            )
            await self.conn.commit()
            return cursor.rowcount or 0

    # ------------------------------------------------------------------
    # Active Temporary Punishments
    # ------------------------------------------------------------------

    async def add_active_punishment(
        self,
        guild_id: int,
        user_id: int,
        punishment_type: str,
        expires_at: str,
        case_id: Optional[int] = None,
    ) -> int:
        # Deactivate any prior active punishment of the same type for this user to avoid duplicates
        await self.execute(
            """
            UPDATE active_punishments
            SET active = 0
            WHERE guild_id = ? AND user_id = ? AND punishment_type = ? AND active = 1
            """,
            (guild_id, user_id, punishment_type),
        )
        return await self.execute(
            """
            INSERT INTO active_punishments (
                guild_id, user_id, punishment_type, case_id, expires_at, active, created_at
            ) VALUES (?, ?, ?, ?, ?, 1, ?)
            """,
            (guild_id, user_id, punishment_type, case_id, expires_at, utc_now_iso()),
        )

    async def has_active_punishment(
        self, guild_id: int, user_id: int, punishment_type: str
    ) -> bool:
        row = await self.fetchone(
            """
            SELECT 1 AS found FROM active_punishments
            WHERE guild_id = ? AND user_id = ? AND punishment_type = ? AND active = 1
            """,
            (guild_id, user_id, punishment_type),
        )
        return row is not None

    async def get_due_punishments(self, now_iso: Optional[str] = None) -> list[dict[str, Any]]:
        now_val = now_iso or utc_now_iso()
        return await self.fetchall(
            """
            SELECT * FROM active_punishments
            WHERE active = 1 AND expires_at <= ?
            ORDER BY expires_at ASC
            """,
            (now_val,),
        )

    async def deactivate_punishment(self, punishment_id: int) -> None:
        await self.execute(
            "UPDATE active_punishments SET active = 0 WHERE id = ?",
            (punishment_id,),
        )

    async def deactivate_user_punishment(
        self, guild_id: int, user_id: int, punishment_type: str
    ) -> None:
        await self.execute(
            """
            UPDATE active_punishments SET active = 0
            WHERE guild_id = ? AND user_id = ? AND punishment_type = ? AND active = 1
            """,
            (guild_id, user_id, punishment_type),
        )

    # ------------------------------------------------------------------
    # AutoMod Violations
    # ------------------------------------------------------------------

    async def record_automod_violation(
        self,
        guild_id: int,
        user_id: int,
        rule_name: str,
        severity: int = 1,
        details: Optional[str] = None,
    ) -> int:
        await self.execute(
            """
            INSERT INTO automod_violations (guild_id, user_id, rule_name, severity, details, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (guild_id, user_id, rule_name, severity, details, utc_now_iso()),
        )
        row = await self.fetchone(
            "SELECT COUNT(*) AS cnt FROM automod_violations WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        return int(row["cnt"]) if row else 1

    async def get_automod_violation_count(self, guild_id: int, user_id: int) -> int:
        row = await self.fetchone(
            "SELECT COUNT(*) AS cnt FROM automod_violations WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        return int(row["cnt"]) if row else 0

    async def reset_automod_violations(self, guild_id: int, user_id: int) -> None:
        await self.execute(
            "DELETE FROM automod_violations WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
