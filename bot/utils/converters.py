"""Input converters and validation helpers."""

from __future__ import annotations

import re
from typing import Optional

_DURATION_PATTERN = re.compile(r"(\d+)\s*([smhdw])", re.IGNORECASE)
_USER_ID_PATTERN = re.compile(r"(?:<@!?)?(\d{15,22})>?")

_UNIT_SECONDS = {
    "s": 1,
    "m": 60,
    "h": 3600,
    "d": 86400,
    "w": 604800,
}

# Discord native timeout maximum is 28 days
MAX_TIMEOUT_SECONDS = 28 * 86400


def parse_duration(raw: str, max_seconds: Optional[int] = None) -> int:
    """Parse a duration string like '10m', '2h30m', '7d' into seconds."""
    if not raw or not raw.strip():
        raise ValueError("Duration cannot be empty.")

    cleaned = raw.strip()
    matches = _DURATION_PATTERN.findall(cleaned)
    if not matches:
        raise ValueError(
            "Invalid duration format. Use units like `30s`, `10m`, `2h`, `7d`, `1w`."
        )

    # Ensure no unexpected garbage characters remain
    reconstructed = "".join(f"{val}{unit}" for val, unit in matches)
    if reconstructed.lower() != re.sub(r"\s+", "", cleaned).lower():
        raise ValueError(
            "Invalid duration format. Use units like `30s`, `10m`, `2h`, `7d`, `1w`."
        )

    total = sum(int(val) * _UNIT_SECONDS[unit.lower()] for val, unit in matches)
    if total <= 0:
        raise ValueError("Duration must be greater than 0 seconds.")
    if max_seconds is not None and total > max_seconds:
        raise ValueError(
            f"Duration exceeds the maximum allowed ({format_duration(max_seconds)})."
        )
    return total


def format_duration(seconds: Optional[int]) -> str:
    """Format a duration in seconds into a human-readable string."""
    if seconds is None:
        return "Permanent"
    if seconds <= 0:
        return "0s"

    parts: list[str] = []
    remaining = int(seconds)
    for unit_name, unit_secs in (
        ("w", 604800),
        ("d", 86400),
        ("h", 3600),
        ("m", 60),
        ("s", 1),
    ):
        count, remaining = divmod(remaining, unit_secs)
        if count:
            parts.append(f"{count}{unit_name}")
    return " ".join(parts) if parts else "0s"


def parse_user_ids(raw: str, max_ids: int = 50) -> list[int]:
    """Extract unique Discord user IDs from mentions or raw IDs."""
    if not raw or not raw.strip():
        return []
    found = _USER_ID_PATTERN.findall(raw)
    seen: set[int] = set()
    result: list[int] = []
    for item in found:
        uid = int(item)
        if uid not in seen:
            seen.add(uid)
            result.append(uid)
        if len(result) >= max_ids:
            break
    return result


def sanitize_reason(reason: Optional[str], default: str = "No reason provided.") -> str:
    """Clean and bound a moderation reason to Discord's 512-character audit limit."""
    if not reason or not reason.strip():
        return default
    cleaned = " ".join(reason.strip().split())
    if len(cleaned) > 500:
        return cleaned[:497] + "..."
    return cleaned
