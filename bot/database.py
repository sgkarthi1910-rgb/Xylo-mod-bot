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
    (1, "warn", None),         # 1st violation: Automatic warning
    (2, "warn", None),         # 2nd violation: Second warning
    (3, "timeout", 300),       # 3rd violation: 5-minute timeout
    (4, "timeout", 1800),      # 4th violation: 30-minute timeout
    (5, "timeout", 7200),      # 5th violation: 2-hour timeout
    (6, "kick", None),         # 6th+: Staff review / kick or ban (guarded)
]


def utc_now_iso() -> str:
    """Return current UTC time as ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


class Database:
    """Async SQLite wrapper with parameterized queries, migrations, and locking."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self._conn: Optional[aiosqlite.Connection] = None
        self._lock = asyncio.Lock()
        self._guild_config_cache: dict[int, dict[str, Any]] = {}
        self._automod_config_cache: dict[int, dict[str, Any]] = {}
        self._whitelist_cache: dict[tuple[int, int], bool] = {}

    async def connect(self) -> None:
        """Open connection, initialize schema, and apply non-destructive migrations."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.db_path)
        self._conn.row_factory = aiosqlite.Row
        schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
        await self._conn.executescript(schema_sql)
        await self._migrate_existing_tables()
        await self._conn.commit()

    async def _migrate_existing_tables(self) -> None:
        """Add any new columns to pre-existing SQLite tables safely."""
        migrations: dict[str, list[tuple[str, str]]] = {
            "guild_configs": [
                ("warning_log_channel_id", "INTEGER"),
                ("timeout_log_channel_id", "INTEGER"),
                ("ban_log_channel_id", "INTEGER"),
                ("raid_alert_channel_id", "INTEGER"),
                ("security_alert_channel_id", "INTEGER"),
                ("log_retention_days", "INTEGER NOT NULL DEFAULT 90"),
                ("log_categories_config", "TEXT"),
            ],
            "moderation_cases": [
                ("severity", "TEXT"),
                ("confidence", "REAL"),
                ("evidence", "TEXT"),
            ],
            "automod_configs": [
                ("sensitivity", "TEXT NOT NULL DEFAULT 'medium'"),
                ("anti_abuse", "INTEGER NOT NULL DEFAULT 1"),
                ("impersonation_protection", "INTEGER NOT NULL DEFAULT 1"),
                ("mass_bot_join", "INTEGER NOT NULL DEFAULT 1"),
                ("lockdown_duration_seconds", "INTEGER NOT NULL DEFAULT 600"),
                ("violation_decay_hours", "INTEGER NOT NULL DEFAULT 24"),
                ("confidence_threshold", "REAL NOT NULL DEFAULT 0.65"),
            ],
            "automod_violations": [
                ("category", "TEXT NOT NULL DEFAULT 'spam'"),
                ("confidence", "REAL NOT NULL DEFAULT 1.0"),
                ("score_delta", "REAL NOT NULL DEFAULT 1.0"),
                ("evidence", "TEXT"),
                ("incident_hash", "TEXT"),
            ],
            "message_snapshots": [
                ("original_content", "TEXT"),
                ("edit_log_channel_id", "INTEGER"),
                ("edit_log_message_id", "INTEGER"),
                ("edit_count", "INTEGER NOT NULL DEFAULT 0"),
            ],
        }
        for table, cols in migrations.items():
            cursor = await self.conn.execute(f"PRAGMA table_info({table})")
            existing_cols = {row["name"] for row in await cursor.fetchall()}
            for col_name, col_def in cols:
                if col_name not in existing_cols:
                    await self.conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}"
                    )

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
        cached = self._guild_config_cache.get(guild_id)
        if cached is not None:
            return dict(cached)

        existing = await self.fetchone(
            "SELECT * FROM guild_configs WHERE guild_id = ?", (guild_id,)
        )
        if existing is not None:
            self._guild_config_cache[guild_id] = dict(existing)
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
        created = await self.fetchone(
            "SELECT * FROM guild_configs WHERE guild_id = ?", (guild_id,)
        ) or {}
        if created:
            self._guild_config_cache[guild_id] = dict(created)
        return created

    async def update_guild_config(self, guild_id: int, **fields: Any) -> dict[str, Any]:
        """Update allowed columns on guild_configs."""
        allowed = {
            "mod_log_channel_id",
            "automod_log_channel_id",
            "warning_log_channel_id",
            "timeout_log_channel_id",
            "ban_log_channel_id",
            "raid_alert_channel_id",
            "security_alert_channel_id",
            "mute_role_id",
            "leader_role_id",
            "head_mod_role_id",
            "senior_mod_role_id",
            "moderator_role_id",
            "trial_mod_role_id",
            "dm_notifications",
            "allow_auto_ban",
            "allow_auto_kick",
            "log_retention_days",
            "log_categories_config",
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
        self._guild_config_cache.pop(guild_id, None)
        return await self.ensure_guild_config(guild_id)

    async def ensure_automod_config(self, guild_id: int) -> dict[str, Any]:
        """Return automod_configs row with decoded JSON lists."""
        cached = self._automod_config_cache.get(guild_id)
        if cached is not None:
            return dict(cached)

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
        self._automod_config_cache[guild_id] = dict(existing)
        return existing

    async def update_automod_config(self, guild_id: int, **fields: Any) -> dict[str, Any]:
        """Update allowed columns on automod_configs."""
        allowed = {
            "enabled",
            "sensitivity",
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
            "confidence_threshold",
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
        self._automod_config_cache.pop(guild_id, None)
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
    # Members, Whitelist & Blocked Items
    # ------------------------------------------------------------------

    async def ensure_member(self, guild_id: int, user_id: int) -> dict[str, Any]:
        row = await self.fetchone(
            "SELECT * FROM members WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        if row is not None:
            return row
        now = utc_now_iso()
        await self.execute(
            """
            INSERT INTO members (guild_id, user_id, violation_score, total_violations, is_whitelisted, updated_at)
            VALUES (?, ?, 0.0, 0, 0, ?)
            """,
            (guild_id, user_id, now),
        )
        return await self.fetchone(
            "SELECT * FROM members WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ) or {}

    async def update_member_score(
        self,
        guild_id: int,
        user_id: int,
        score_delta: float,
        decay_hours: int = 24,
    ) -> tuple[float, int]:
        """Apply time-based decay to existing score, add delta, and persist."""
        member = await self.ensure_member(guild_id, user_id)
        current_score = float(member.get("violation_score", 0.0))
        total_violations = int(member.get("total_violations", 0))
        last_at = member.get("last_violation_at")

        now_dt = datetime.now(timezone.utc)
        if last_at and current_score > 0 and decay_hours > 0:
            try:
                last_dt = datetime.fromisoformat(str(last_at))
                elapsed_hours = max(0.0, (now_dt - last_dt).total_seconds() / 3600.0)
                decay_factor = max(0.0, 1.0 - (elapsed_hours / float(decay_hours)))
                current_score *= decay_factor
            except ValueError:
                pass

        new_score = round(max(0.0, current_score + score_delta), 2)
        new_total = total_violations + 1
        now_iso = now_dt.isoformat()
        await self.execute(
            """
            UPDATE members
            SET violation_score = ?, total_violations = ?, last_violation_at = ?, updated_at = ?
            WHERE guild_id = ? AND user_id = ?
            """,
            (new_score, new_total, now_iso, now_iso, guild_id, user_id),
        )
        return new_score, new_total

    async def set_member_whitelist(
        self, guild_id: int, user_id: int, whitelisted: bool, added_by: int
    ) -> None:
        await self.ensure_member(guild_id, user_id)
        await self.execute(
            "UPDATE members SET is_whitelisted = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
            (1 if whitelisted else 0, utc_now_iso(), guild_id, user_id),
        )
        if whitelisted:
            await self.execute(
                """
                INSERT OR IGNORE INTO automod_whitelist (guild_id, entity_type, entity_id, added_by, created_at)
                VALUES (?, 'member', ?, ?, ?)
                """,
                (guild_id, user_id, added_by, utc_now_iso()),
            )
        else:
            await self.execute(
                "DELETE FROM automod_whitelist WHERE guild_id = ? AND entity_type = 'member' AND entity_id = ?",
                (guild_id, user_id),
            )

        self._whitelist_cache[(guild_id, user_id)] = bool(whitelisted)

    async def is_member_whitelisted(self, guild_id: int, user_id: int) -> bool:
        key = (guild_id, user_id)
        if key in self._whitelist_cache:
            return self._whitelist_cache[key]
        row = await self.fetchone(
            "SELECT is_whitelisted FROM members WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        res = bool(row and row.get("is_whitelisted"))
        self._whitelist_cache[key] = res
        return res

    async def add_blocked_item(
        self,
        guild_id: int,
        item_type: str,
        value: str,
        added_by: int,
        severity: str = "medium",
    ) -> None:
        await self.execute(
            """
            INSERT OR REPLACE INTO blocked_items (guild_id, item_type, value, severity, added_by, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (guild_id, item_type, value.strip().lower(), severity, added_by, utc_now_iso()),
        )

    async def remove_blocked_item(self, guild_id: int, item_type: str, value: str) -> None:
        await self.execute(
            "DELETE FROM blocked_items WHERE guild_id = ? AND item_type = ? AND value = ?",
            (guild_id, item_type, value.strip().lower()),
        )

    async def get_blocked_items(self, guild_id: int, item_type: Optional[str] = None) -> list[dict[str, Any]]:
        if item_type:
            return await self.fetchall(
                "SELECT * FROM blocked_items WHERE guild_id = ? AND item_type = ? ORDER BY value ASC",
                (guild_id, item_type),
            )
        return await self.fetchall(
            "SELECT * FROM blocked_items WHERE guild_id = ? ORDER BY item_type, value ASC",
            (guild_id,),
        )

    # ------------------------------------------------------------------
    # Raid Events
    # ------------------------------------------------------------------

    async def create_raid_event(
        self,
        guild_id: int,
        join_count: int,
        lockdown_until: Optional[str],
        details: str,
    ) -> int:
        return await self.execute(
            """
            INSERT INTO raid_events (guild_id, triggered_at, join_count, lockdown_active, lockdown_until, details)
            VALUES (?, ?, ?, 1, ?, ?)
            """,
            (guild_id, utc_now_iso(), join_count, lockdown_until, details),
        )

    async def get_active_raid(self, guild_id: int) -> Optional[dict[str, Any]]:
        return await self.fetchone(
            "SELECT * FROM raid_events WHERE guild_id = ? AND lockdown_active = 1 ORDER BY id DESC LIMIT 1",
            (guild_id,),
        )

    async def get_due_raid_lockdowns(self, now_iso: Optional[str] = None) -> list[dict[str, Any]]:
        now_val = now_iso or utc_now_iso()
        return await self.fetchall(
            "SELECT * FROM raid_events WHERE lockdown_active = 1 AND lockdown_until IS NOT NULL AND lockdown_until <= ?",
            (now_val,),
        )

    async def resolve_raid_event(self, guild_id: int, resolved_by: Optional[int] = None) -> None:
        await self.execute(
            """
            UPDATE raid_events
            SET lockdown_active = 0, resolved_at = ?, resolved_by = ?
            WHERE guild_id = ? AND lockdown_active = 1
            """,
            (utc_now_iso(), resolved_by, guild_id),
        )

    # ------------------------------------------------------------------
    # Appeals
    # ------------------------------------------------------------------

    async def create_appeal(
        self, guild_id: int, user_id: int, reason: str, case_id: Optional[int] = None
    ) -> dict[str, Any]:
        now = utc_now_iso()
        appeal_id = await self.execute(
            """
            INSERT INTO appeals (guild_id, user_id, case_id, reason, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, 'pending', ?, ?)
            """,
            (guild_id, user_id, case_id, reason, now, now),
        )
        row = await self.fetchone("SELECT * FROM appeals WHERE appeal_id = ?", (appeal_id,))
        assert row is not None
        return row

    async def get_appeal(self, guild_id: int, appeal_id: int) -> Optional[dict[str, Any]]:
        return await self.fetchone(
            "SELECT * FROM appeals WHERE guild_id = ? AND appeal_id = ?",
            (guild_id, appeal_id),
        )

    async def get_appeals(
        self, guild_id: int, status: Optional[str] = None, limit: int = 25
    ) -> list[dict[str, Any]]:
        if status:
            return await self.fetchall(
                "SELECT * FROM appeals WHERE guild_id = ? AND status = ? ORDER BY appeal_id DESC LIMIT ?",
                (guild_id, status, limit),
            )
        return await self.fetchall(
            "SELECT * FROM appeals WHERE guild_id = ? ORDER BY appeal_id DESC LIMIT ?",
            (guild_id, limit),
        )

    async def update_appeal(
        self, guild_id: int, appeal_id: int, status: str, reviewed_by: int, review_note: str
    ) -> Optional[dict[str, Any]]:
        await self.execute(
            """
            UPDATE appeals SET status = ?, reviewed_by = ?, review_note = ?, updated_at = ?
            WHERE guild_id = ? AND appeal_id = ?
            """,
            (status, reviewed_by, review_note, utc_now_iso(), guild_id, appeal_id),
        )
        return await self.get_appeal(guild_id, appeal_id)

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
        severity: Optional[str] = None,
        confidence: Optional[float] = None,
        evidence: Optional[str] = None,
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
                    channel_id, status, severity, confidence, evidence, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    severity,
                    confidence,
                    evidence,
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

    async def get_guild_stats(self, guild_id: int) -> dict[str, Any]:
        """Return aggregate moderation statistics for /modstats."""
        total_cases = await self.fetchone(
            "SELECT COUNT(*) AS cnt FROM moderation_cases WHERE guild_id = ?", (guild_id,)
        )
        by_action = await self.fetchall(
            "SELECT action, COUNT(*) AS cnt FROM moderation_cases WHERE guild_id = ? GROUP BY action ORDER BY cnt DESC LIMIT 10",
            (guild_id,),
        )
        active_warns = await self.fetchone(
            "SELECT COUNT(*) AS cnt FROM warnings WHERE guild_id = ? AND active = 1", (guild_id,)
        )
        total_violations = await self.fetchone(
            "SELECT COUNT(*) AS cnt FROM automod_violations WHERE guild_id = ?", (guild_id,)
        )
        raids = await self.fetchone(
            "SELECT COUNT(*) AS cnt FROM raid_events WHERE guild_id = ?", (guild_id,)
        )
        return {
            "total_cases": total_cases["cnt"] if total_cases else 0,
            "by_action": by_action,
            "active_warnings": active_warns["cnt"] if active_warns else 0,
            "total_automod_violations": total_violations["cnt"] if total_violations else 0,
            "raid_events": raids["cnt"] if raids else 0,
        }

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
        category: str = "spam",
        severity: str = "medium",
        confidence: float = 1.0,
        score_delta: float = 1.0,
        details: Optional[str] = None,
        evidence: Optional[str] = None,
        incident_hash: Optional[str] = None,
    ) -> int:
        await self.execute(
            """
            INSERT INTO automod_violations (
                guild_id, user_id, category, rule_name, severity,
                confidence, score_delta, details, evidence, incident_hash, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                guild_id,
                user_id,
                category,
                rule_name,
                severity,
                confidence,
                score_delta,
                details,
                evidence,
                incident_hash,
                utc_now_iso(),
            ),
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

    # ------------------------------------------------------------------
    # Comprehensive Activity & Audit Logs
    # ------------------------------------------------------------------

    async def record_activity_log(
        self,
        guild_id: int,
        category: str,
        event_type: str,
        actor_id: Optional[int] = None,
        target_id: Optional[int] = None,
        channel_id: Optional[int] = None,
        message_id: Optional[int] = None,
        before_state: Optional[str] = None,
        after_state: Optional[str] = None,
        event_timestamp: Optional[str] = None,
        audit_log_id: Optional[int] = None,
        evidence_metadata: Optional[str] = None,
        dedup_key: Optional[str] = None,
    ) -> dict[str, Any]:
        ts = event_timestamp or utc_now_iso()
        log_id = await self.execute(
            """
            INSERT INTO activity_logs (
                guild_id, category, event_type, actor_id, target_id,
                channel_id, message_id, before_state, after_state,
                event_timestamp, audit_log_id, evidence_metadata, dedup_key, delivered
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (
                guild_id,
                category,
                event_type,
                actor_id,
                target_id,
                channel_id,
                message_id,
                before_state,
                after_state,
                ts,
                audit_log_id,
                evidence_metadata,
                dedup_key,
            ),
        )
        row = await self.fetchone("SELECT * FROM activity_logs WHERE log_id = ?", (log_id,))
        assert row is not None
        return row

    async def mark_activity_delivered(self, log_id: int) -> None:
        await self.execute(
            "UPDATE activity_logs SET delivered = 1 WHERE log_id = ?", (log_id,)
        )

    async def query_activity_logs(
        self,
        guild_id: int,
        category: Optional[str] = None,
        user_id: Optional[int] = None,
        channel_id: Optional[int] = None,
        message_id: Optional[int] = None,
        event_type: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        search_text: Optional[str] = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses = ["guild_id = ?"]
        params: list[Any] = [guild_id]

        if category and category != "all":
            clauses.append("category = ?")
            params.append(category)
        if user_id is not None:
            clauses.append("(actor_id = ? OR target_id = ?)")
            params.extend([user_id, user_id])
        if channel_id is not None:
            clauses.append("channel_id = ?")
            params.append(channel_id)
        if message_id is not None:
            clauses.append("message_id = ?")
            params.append(message_id)
        if event_type:
            clauses.append("event_type LIKE ?")
            params.append(f"%{event_type.strip()}%")
        if date_from:
            clauses.append("event_timestamp >= ?")
            params.append(date_from)
        if date_to:
            clauses.append("event_timestamp <= ?")
            params.append(date_to)
        if search_text:
            like = f"%{search_text.strip()}%"
            clauses.append(
                "(event_type LIKE ? OR COALESCE(before_state, '') LIKE ? "
                "OR COALESCE(after_state, '') LIKE ? OR COALESCE(evidence_metadata, '') LIKE ?)"
            )
            params.extend([like, like, like, like])

        where_sql = " AND ".join(clauses)
        params.append(max(1, min(limit, 1000)))
        return await self.fetchall(
            f"SELECT * FROM activity_logs WHERE {where_sql} ORDER BY log_id DESC LIMIT ?",
            tuple(params),
        )

    async def apply_log_retention(self, guild_id: int, cutoff_iso: str) -> int:
        async with self._lock:
            cursor = await self.conn.execute(
                "DELETE FROM activity_logs WHERE guild_id = ? AND event_timestamp < ?",
                (guild_id, cutoff_iso),
            )
            await self.conn.execute(
                "DELETE FROM message_snapshots WHERE guild_id = ? AND updated_at < ?",
                (guild_id, cutoff_iso),
            )
            await self.conn.commit()
            return cursor.rowcount or 0

    async def upsert_message_snapshot(
        self,
        message_id: int,
        guild_id: int,
        channel_id: int,
        author_id: int,
        author_name: str,
        content: str,
        attachments: list[dict[str, Any]],
        embeds_count: int = 0,
        reply_to_id: Optional[int] = None,
        created_at: Optional[str] = None,
        original_content: Optional[str] = None,
    ) -> None:
        now = utc_now_iso()
        await self.execute(
            """
            INSERT INTO message_snapshots (
                message_id, guild_id, channel_id, author_id, author_name,
                content, original_content, attachments, embeds_count, reply_to_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(message_id) DO UPDATE SET
                content = excluded.content,
                original_content = COALESCE(message_snapshots.original_content, excluded.original_content),
                attachments = excluded.attachments,
                embeds_count = excluded.embeds_count,
                updated_at = excluded.updated_at
            """,
            (
                message_id,
                guild_id,
                channel_id,
                author_id,
                author_name,
                content,
                original_content if original_content is not None else content,
                json.dumps(attachments),
                embeds_count,
                reply_to_id,
                created_at or now,
                now,
            ),
        )

    async def set_snapshot_edit_log(
        self,
        message_id: int,
        edit_log_channel_id: int,
        edit_log_message_id: int,
        edit_count: int,
    ) -> None:
        await self.execute(
            """
            UPDATE message_snapshots
            SET edit_log_channel_id = ?, edit_log_message_id = ?, edit_count = ?, updated_at = ?
            WHERE message_id = ?
            """,
            (edit_log_channel_id, edit_log_message_id, edit_count, utc_now_iso(), message_id),
        )

    async def get_message_snapshot(self, message_id: int) -> Optional[dict[str, Any]]:
        return await self.fetchone(
            "SELECT * FROM message_snapshots WHERE message_id = ?", (message_id,)
        )

    async def get_message_snapshots(self, message_ids: list[int]) -> dict[int, dict[str, Any]]:
        if not message_ids:
            return {}
        placeholders = ",".join("?" for _ in message_ids)
        rows = await self.fetchall(
            f"SELECT * FROM message_snapshots WHERE message_id IN ({placeholders})",
            tuple(message_ids),
        )
        return {int(r["message_id"]): r for r in rows}

    async def get_activity_log_stats(self, guild_id: int) -> dict[str, Any]:
        total_row = await self.fetchone(
            "SELECT COUNT(*) AS total, SUM(CASE WHEN delivered = 1 THEN 1 ELSE 0 END) AS delivered FROM activity_logs WHERE guild_id = ?",
            (guild_id,),
        )
        snap_row = await self.fetchone(
            "SELECT COUNT(*) AS snapshots FROM message_snapshots WHERE guild_id = ?",
            (guild_id,),
        )
        return {
            "total_logs": int((total_row or {}).get("total") or 0),
            "delivered_logs": int((total_row or {}).get("delivered") or 0),
            "cached_snapshots": int((snap_row or {}).get("snapshots") or 0),
        }

    async def backup_database(self, backup_path: Path) -> Path:
        """Create a consistent SQLite hot backup file."""
        backup_path.parent.mkdir(parents=True, exist_ok=True)
        async with self._lock:
            dest = await aiosqlite.connect(backup_path)
            try:
                await self.conn.backup(dest)
            finally:
                await dest.close()
        return backup_path

    # ------------------------------------------------------------------
    # Tickets, Welcome, Reaction Roles, Giveaways, Polls & Leveling
    # ------------------------------------------------------------------

    async def ensure_ticket_config(self, guild_id: int) -> dict[str, Any]:
        row = await self.fetchone("SELECT * FROM ticket_configs WHERE guild_id = ?", (guild_id,))
        if row is not None:
            return row
        now = utc_now_iso()
        await self.execute(
            "INSERT INTO ticket_configs (guild_id, updated_at) VALUES (?, ?)",
            (guild_id, now),
        )
        row = await self.fetchone("SELECT * FROM ticket_configs WHERE guild_id = ?", (guild_id,))
        assert row is not None
        return row

    async def update_ticket_config(self, guild_id: int, **fields: Any) -> dict[str, Any]:
        await self.ensure_ticket_config(guild_id)
        allowed = {"category_id", "staff_role_id", "transcript_channel_id"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if updates:
            updates["updated_at"] = utc_now_iso()
            cols = ", ".join(f"{k} = ?" for k in updates)
            await self.execute(
                f"UPDATE ticket_configs SET {cols} WHERE guild_id = ?",
                (*updates.values(), guild_id),
            )
        return await self.ensure_ticket_config(guild_id)

    async def create_ticket(
        self, guild_id: int, channel_id: int, user_id: int, topic: str = "Support"
    ) -> dict[str, Any]:
        tid = await self.execute(
            "INSERT INTO tickets (guild_id, channel_id, user_id, topic, status, created_at) VALUES (?, ?, ?, ?, 'open', ?)",
            (guild_id, channel_id, user_id, topic, utc_now_iso()),
        )
        row = await self.fetchone("SELECT * FROM tickets WHERE ticket_id = ?", (tid,))
        assert row is not None
        return row

    async def get_open_ticket_by_channel(self, channel_id: int) -> Optional[dict[str, Any]]:
        return await self.fetchone(
            "SELECT * FROM tickets WHERE channel_id = ? AND status = 'open'", (channel_id,)
        )

    async def get_open_ticket_by_user(self, guild_id: int, user_id: int) -> Optional[dict[str, Any]]:
        return await self.fetchone(
            "SELECT * FROM tickets WHERE guild_id = ? AND user_id = ? AND status = 'open'",
            (guild_id, user_id),
        )

    async def close_ticket(self, ticket_id: int, closed_by: int) -> None:
        await self.execute(
            "UPDATE tickets SET status = 'closed', closed_by = ?, closed_at = ? WHERE ticket_id = ?",
            (closed_by, utc_now_iso(), ticket_id),
        )

    async def ensure_welcome_config(self, guild_id: int) -> dict[str, Any]:
        row = await self.fetchone("SELECT * FROM welcome_configs WHERE guild_id = ?", (guild_id,))
        if row is not None:
            return row
        await self.execute(
            "INSERT INTO welcome_configs (guild_id, updated_at) VALUES (?, ?)",
            (guild_id, utc_now_iso()),
        )
        row = await self.fetchone("SELECT * FROM welcome_configs WHERE guild_id = ?", (guild_id,))
        assert row is not None
        return row

    async def update_welcome_config(self, guild_id: int, **fields: Any) -> dict[str, Any]:
        await self.ensure_welcome_config(guild_id)
        allowed = {
            "welcome_enabled", "welcome_channel_id", "welcome_message",
            "leave_enabled", "leave_channel_id", "leave_message",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if updates:
            updates["updated_at"] = utc_now_iso()
            cols = ", ".join(f"{k} = ?" for k in updates)
            await self.execute(
                f"UPDATE welcome_configs SET {cols} WHERE guild_id = ?",
                (*updates.values(), guild_id),
            )
        return await self.ensure_welcome_config(guild_id)

    async def add_reaction_role(
        self, guild_id: int, message_id: int, channel_id: int, emoji: str, role_id: int
    ) -> None:
        await self.execute(
            """
            INSERT INTO reaction_roles (guild_id, message_id, channel_id, emoji, role_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(guild_id, message_id, emoji) DO UPDATE SET role_id = excluded.role_id
            """,
            (guild_id, message_id, channel_id, emoji, role_id, utc_now_iso()),
        )

    async def remove_reaction_role(self, guild_id: int, message_id: int, emoji: str) -> None:
        await self.execute(
            "DELETE FROM reaction_roles WHERE guild_id = ? AND message_id = ? AND emoji = ?",
            (guild_id, message_id, emoji),
        )

    async def get_reaction_role(
        self, guild_id: int, message_id: int, emoji: str
    ) -> Optional[dict[str, Any]]:
        return await self.fetchone(
            "SELECT * FROM reaction_roles WHERE guild_id = ? AND message_id = ? AND emoji = ?",
            (guild_id, message_id, emoji),
        )

    async def list_reaction_roles(self, guild_id: int) -> list[dict[str, Any]]:
        return await self.fetchall(
            "SELECT * FROM reaction_roles WHERE guild_id = ? ORDER BY id DESC", (guild_id,)
        )

    async def create_giveaway(
        self, guild_id: int, channel_id: int, host_id: int, prize: str, winner_count: int, ends_at: str
    ) -> dict[str, Any]:
        gid = await self.execute(
            "INSERT INTO giveaways (guild_id, channel_id, host_id, prize, winner_count, ends_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (guild_id, channel_id, host_id, prize, winner_count, ends_at, utc_now_iso()),
        )
        row = await self.fetchone("SELECT * FROM giveaways WHERE giveaway_id = ?", (gid,))
        assert row is not None
        return row

    async def set_giveaway_message(self, giveaway_id: int, message_id: int) -> None:
        await self.execute("UPDATE giveaways SET message_id = ? WHERE giveaway_id = ?", (message_id, giveaway_id))

    async def add_giveaway_entrant(self, giveaway_id: int, user_id: int) -> tuple[bool, int]:
        row = await self.fetchone("SELECT entrants, ended FROM giveaways WHERE giveaway_id = ?", (giveaway_id,))
        if row is None or row["ended"]:
            return False, 0
        entrants = json.loads(row["entrants"] or "[]")
        if user_id in entrants:
            return False, len(entrants)
        entrants.append(user_id)
        await self.execute("UPDATE giveaways SET entrants = ? WHERE giveaway_id = ?", (json.dumps(entrants), giveaway_id))
        return True, len(entrants)

    async def get_giveaway(self, giveaway_id: int) -> Optional[dict[str, Any]]:
        return await self.fetchone("SELECT * FROM giveaways WHERE giveaway_id = ?", (giveaway_id,))

    async def get_due_giveaways(self, now_iso: str) -> list[dict[str, Any]]:
        return await self.fetchall(
            "SELECT * FROM giveaways WHERE ended = 0 AND ends_at <= ?", (now_iso,)
        )

    async def list_active_giveaways(self, guild_id: int) -> list[dict[str, Any]]:
        return await self.fetchall(
            "SELECT * FROM giveaways WHERE guild_id = ? AND ended = 0 ORDER BY ends_at ASC", (guild_id,)
        )

    async def finish_giveaway(self, giveaway_id: int, winners: list[int]) -> None:
        await self.execute(
            "UPDATE giveaways SET ended = 1, winners = ? WHERE giveaway_id = ?",
            (json.dumps(winners), giveaway_id),
        )

    async def create_poll(
        self, guild_id: int, channel_id: int, author_id: int, question: str, options: list[str]
    ) -> dict[str, Any]:
        pid = await self.execute(
            "INSERT INTO polls (guild_id, channel_id, author_id, question, options, votes, created_at) VALUES (?, ?, ?, ?, ?, '{}', ?)",
            (guild_id, channel_id, author_id, question, json.dumps(options), utc_now_iso()),
        )
        row = await self.fetchone("SELECT * FROM polls WHERE poll_id = ?", (pid,))
        assert row is not None
        return row

    async def set_poll_message(self, poll_id: int, message_id: int) -> None:
        await self.execute("UPDATE polls SET message_id = ? WHERE poll_id = ?", (message_id, poll_id))

    async def record_poll_vote(self, poll_id: int, user_id: int, option_idx: int) -> Optional[dict[str, Any]]:
        row = await self.fetchone("SELECT * FROM polls WHERE poll_id = ?", (poll_id,))
        if row is None:
            return None
        votes: dict[str, int] = json.loads(row["votes"] or "{}")
        votes[str(user_id)] = option_idx
        await self.execute("UPDATE polls SET votes = ? WHERE poll_id = ?", (json.dumps(votes), poll_id))
        row["votes"] = json.dumps(votes)
        return row

    async def ensure_leveling_config(self, guild_id: int) -> dict[str, Any]:
        row = await self.fetchone("SELECT * FROM leveling_configs WHERE guild_id = ?", (guild_id,))
        if row is not None:
            return row
        await self.execute(
            "INSERT INTO leveling_configs (guild_id, updated_at) VALUES (?, ?)",
            (guild_id, utc_now_iso()),
        )
        row = await self.fetchone("SELECT * FROM leveling_configs WHERE guild_id = ?", (guild_id,))
        assert row is not None
        return row

    async def update_leveling_config(self, guild_id: int, **fields: Any) -> dict[str, Any]:
        await self.ensure_leveling_config(guild_id)
        allowed = {"enabled", "announce_channel_id", "xp_per_message", "cooldown_seconds"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if updates:
            updates["updated_at"] = utc_now_iso()
            cols = ", ".join(f"{k} = ?" for k in updates)
            await self.execute(
                f"UPDATE leveling_configs SET {cols} WHERE guild_id = ?",
                (*updates.values(), guild_id),
            )
        return await self.ensure_leveling_config(guild_id)

    async def get_user_level(self, guild_id: int, user_id: int) -> dict[str, Any]:
        row = await self.fetchone(
            "SELECT * FROM user_levels WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
        )
        if row is not None:
            return row
        await self.execute(
            "INSERT INTO user_levels (guild_id, user_id, xp, level, total_messages, updated_at) VALUES (?, ?, 0, 0, 0, ?)",
            (guild_id, user_id, utc_now_iso()),
        )
        row = await self.fetchone(
            "SELECT * FROM user_levels WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
        )
        assert row is not None
        return row

    async def add_user_xp(self, guild_id: int, user_id: int, xp_delta: int) -> tuple[dict[str, Any], bool]:
        cur = await self.get_user_level(guild_id, user_id)
        new_xp = max(0, int(cur["xp"]) + xp_delta)
        old_level = int(cur["level"])
        # Level formula: level = floor(sqrt(xp / 100))
        new_level = int((new_xp / 100) ** 0.5)
        new_msgs = int(cur["total_messages"]) + 1
        await self.execute(
            "UPDATE user_levels SET xp = ?, level = ?, total_messages = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
            (new_xp, new_level, new_msgs, utc_now_iso(), guild_id, user_id),
        )
        updated = await self.get_user_level(guild_id, user_id)
        return updated, new_level > old_level

    async def set_user_xp(self, guild_id: int, user_id: int, xp: int) -> dict[str, Any]:
        await self.get_user_level(guild_id, user_id)
        xp = max(0, int(xp))
        level = int((xp / 100) ** 0.5)
        await self.execute(
            "UPDATE user_levels SET xp = ?, level = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
            (xp, level, utc_now_iso(), guild_id, user_id),
        )
        return await self.get_user_level(guild_id, user_id)

    async def get_leaderboard(self, guild_id: int, limit: int = 10) -> list[dict[str, Any]]:
        return await self.fetchall(
            "SELECT * FROM user_levels WHERE guild_id = ? ORDER BY xp DESC LIMIT ?",
            (guild_id, max(1, min(limit, 50))),
        )
