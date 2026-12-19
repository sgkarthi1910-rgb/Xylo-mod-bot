"""Application configuration loaded from environment variables."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
ROOT_DIR = BASE_DIR.parent

# Load .env from project root or bot directory if present
load_dotenv(ROOT_DIR / ".env")
load_dotenv(BASE_DIR / ".env")


def _parse_optional_int(value: Optional[str]) -> Optional[int]:
    if not value or not value.strip():
        return None
    try:
        return int(value.strip())
    except ValueError:
        return None


@dataclass(frozen=True)
class BotConfig:
    """Immutable runtime configuration for the moderation bot."""

    discord_token: str
    dev_guild_id: Optional[int]
    database_path: Path
    log_level: int
    log_file: Path
    default_role_ids: dict[str, Optional[int]]

    @classmethod
    def from_env(cls, require_token: bool = True) -> "BotConfig":
        token = os.getenv("DISCORD_TOKEN", "").strip()
        if require_token and not token:
            raise RuntimeError(
                "DISCORD_TOKEN is not set. Configure it in .env or environment variables."
            )

        raw_db = os.getenv("DATABASE_PATH", "database/moderation.db").strip()
        db_path = Path(raw_db)
        if not db_path.is_absolute():
            db_path = BASE_DIR / db_path

        level_name = os.getenv("LOG_LEVEL", "INFO").strip().upper()
        log_level = getattr(logging, level_name, logging.INFO)

        log_dir = BASE_DIR / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)

        default_roles = {
            "leader_role_id": _parse_optional_int(os.getenv("ROLE_LEADER_ID")),
            "head_mod_role_id": _parse_optional_int(os.getenv("ROLE_HEAD_MOD_ID")),
            "senior_mod_role_id": _parse_optional_int(os.getenv("ROLE_SENIOR_MOD_ID")),
            "moderator_role_id": _parse_optional_int(os.getenv("ROLE_MODERATOR_ID")),
            "trial_mod_role_id": _parse_optional_int(os.getenv("ROLE_TRIAL_MOD_ID")),
        }

        return cls(
            discord_token=token,
            dev_guild_id=_parse_optional_int(os.getenv("DEV_GUILD_ID")),
            database_path=db_path,
            log_level=log_level,
            log_file=log_dir / "bot.log",
            default_role_ids=default_roles,
        )


def setup_logging(config: BotConfig) -> logging.Logger:
    """Configure structured logging without exposing secrets."""
    config.log_file.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root_logger = logging.getLogger()
    root_logger.setLevel(config.log_level)

    if not root_logger.handlers:
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        root_logger.addHandler(console_handler)

        file_handler = logging.FileHandler(config.log_file, encoding="utf-8")
        file_handler.setFormatter(formatter)
        root_logger.addHandler(file_handler)

    # Silence noisy third-party debug logs unless explicitly debugging
    logging.getLogger("discord.http").setLevel(logging.WARNING)
    logging.getLogger("aiosqlite").setLevel(logging.WARNING)
    return logging.getLogger("modbot")
