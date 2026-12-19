"""Automatic moderation detection engine."""

from __future__ import annotations

import re
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import urlparse

import discord

_INVITE_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:discord\.gg|discord\.com/invite|discordapp\.com/invite)/[A-Za-z0-9-]+",
    re.IGNORECASE,
)
_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_CUSTOM_EMOJI_RE = re.compile(r"<a?:[A-Za-z0-9_]+:\d+>")
_UNICODE_EMOJI_RE = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF]"
)
_REPEATED_CHAR_RE = re.compile(r"(.)\1{2,}", re.DOTALL)

DEFAULT_SUSPICIOUS_TLDS = {".ru", ".tk", ".ml", ".ga", ".cf", ".gq", ".xyz", ".top", ".click"}
DEFAULT_SHORTENERS = {"bit.ly", "tinyurl.com", "t.co", "rb.gy", "is.gd", "cutt.ly", "grabify.link", "iplogger.org"}


@dataclass(frozen=True)
class AutoModMatch:
    """Represents a triggered AutoMod rule."""

    rule_name: str
    details: str
    delete_message: bool = True


class AutoModService:
    """Stateful sliding-window and content-based AutoMod analyzer."""

    def __init__(self) -> None:
        # (guild_id, user_id) -> deque of timestamps
        self._spam_buckets: dict[tuple[int, int], deque[float]] = defaultdict(deque)
        self._flood_buckets: dict[tuple[int, int], deque[float]] = defaultdict(deque)
        # (guild_id, user_id) -> deque of (timestamp, normalized_content)
        self._recent_messages: dict[tuple[int, int], deque[tuple[float, str]]] = defaultdict(deque)
        # guild_id -> deque of join timestamps
        self._join_buckets: dict[int, deque[float]] = defaultdict(deque)

    def check_message_rules(
        self,
        guild_id: int,
        user_id: int,
        content: str,
        mention_count: int,
        config: dict[str, Any],
        now: Optional[float] = None,
    ) -> Optional[AutoModMatch]:
        """Run all enabled message-level AutoMod checks and return the first match."""
        if not config.get("enabled", 1):
            return None

        ts = now if now is not None else time.monotonic()
        key = (guild_id, user_id)

        # 1. Anti-spam (rapid messages)
        if config.get("anti_spam", 1):
            window = int(config.get("spam_window_seconds", 5))
            threshold = int(config.get("spam_threshold", 5))
            bucket = self._spam_buckets[key]
            bucket.append(ts)
            while bucket and ts - bucket[0] > window:
                bucket.popleft()
            if len(bucket) >= threshold:
                return AutoModMatch(
                    "anti_spam",
                    f"Sent {len(bucket)} messages within {window}s.",
                )

        # 2. Anti-flood (sustained message burst)
        if config.get("anti_flood", 1):
            window = int(config.get("flood_window_seconds", 10))
            threshold = int(config.get("flood_threshold", 8))
            bucket = self._flood_buckets[key]
            bucket.append(ts)
            while bucket and ts - bucket[0] > window:
                bucket.popleft()
            if len(bucket) >= threshold:
                return AutoModMatch(
                    "anti_flood",
                    f"Flooded {len(bucket)} messages within {window}s.",
                )

        # 3. Duplicate message detection
        normalized = " ".join(content.lower().split())
        if config.get("duplicate_detection", 1) and len(normalized) >= 4:
            recent = self._recent_messages[key]
            recent.append((ts, normalized))
            while recent and ts - recent[0][0] > 30:
                recent.popleft()
            dup_count = sum(1 for _, msg in recent if msg == normalized)
            if dup_count >= 3:
                return AutoModMatch(
                    "duplicate_detection",
                    "Repeated identical message multiple times.",
                )

        # 4. Mention spam
        if config.get("mention_spam", 1):
            limit = int(config.get("mention_limit", 5))
            if mention_count >= limit:
                return AutoModMatch(
                    "mention_spam",
                    f"Excessive mentions ({mention_count} >= {limit}).",
                )

        # 5. Mass emoji spam
        if config.get("emoji_spam", 1):
            limit = int(config.get("emoji_limit", 8))
            emoji_count = len(_CUSTOM_EMOJI_RE.findall(content)) + len(
                _UNICODE_EMOJI_RE.findall(content)
            )
            if emoji_count >= limit:
                return AutoModMatch(
                    "emoji_spam",
                    f"Excessive emojis ({emoji_count} >= {limit}).",
                )

        # 6. Discord invite links
        if config.get("invite_links", 1) and _INVITE_RE.search(content):
            return AutoModMatch(
                "invite_links",
                "Unauthorized Discord invite link.",
            )

        # 7. Suspicious links
        if config.get("suspicious_links", 1):
            allowed = {d.lower().lstrip(".") for d in config.get("allowed_domains", [])}
            for url in _URL_RE.findall(content):
                host = (urlparse(url).hostname or "").lower()
                if not host:
                    continue
                if any(host == a or host.endswith(f".{a}") for a in allowed):
                    continue
                if host in DEFAULT_SHORTENERS or any(host.endswith(tld) for tld in DEFAULT_SUSPICIOUS_TLDS):
                    return AutoModMatch(
                        "suspicious_links",
                        f"Suspicious or shortened link detected (`{host}`).",
                    )

        # 8. Bad-word filtering
        if config.get("bad_words", 1):
            words: list[str] = config.get("bad_words_list", [])
            if words:
                lower_content = content.lower()
                for word in words:
                    w = str(word).strip().lower()
                    if not w:
                        continue
                    if re.search(rf"\b{re.escape(w)}\b", lower_content):
                        return AutoModMatch(
                            "bad_words",
                            "Message contained a prohibited word.",
                        )

        # 9. Excessive capital letters
        if config.get("excessive_caps", 1):
            min_len = int(config.get("caps_min_length", 10))
            max_pct = int(config.get("caps_percentage", 75))
            letters = [ch for ch in content if ch.isalpha()]
            if len(letters) >= min_len:
                upper_count = sum(1 for ch in letters if ch.isupper())
                pct = (upper_count * 100) / len(letters)
                if pct >= max_pct:
                    return AutoModMatch(
                        "excessive_caps",
                        f"Excessive capital letters ({pct:.0f}%).",
                    )

        # 10. Repeated characters
        if config.get("repeated_chars", 1):
            limit = int(config.get("repeated_char_limit", 6))
            for match in _REPEATED_CHAR_RE.finditer(content):
                if len(match.group(0)) >= limit:
                    return AutoModMatch(
                        "repeated_chars",
                        f"Excessive repeated characters (`{match.group(0)[:10]}`).",
                    )

        return None

    def check_member_join(
        self,
        guild_id: int,
        account_created_at: datetime,
        config: dict[str, Any],
        now_dt: Optional[datetime] = None,
        now_mono: Optional[float] = None,
    ) -> list[AutoModMatch]:
        """Evaluate new-account protection and raid detection on member join."""
        if not config.get("enabled", 1):
            return []

        matches: list[AutoModMatch] = []
        current_dt = now_dt or datetime.now(timezone.utc)
        ts = now_mono if now_mono is not None else time.monotonic()

        if config.get("new_account_protection", 1):
            min_hours = int(config.get("min_account_age_hours", 24))
            age_hours = (current_dt - account_created_at).total_seconds() / 3600.0
            if age_hours < min_hours:
                matches.append(
                    AutoModMatch(
                        "new_account_protection",
                        f"Account age is {age_hours:.1f}h (minimum required: {min_hours}h).",
                        delete_message=False,
                    )
                )

        if config.get("raid_detection", 1):
            window = int(config.get("raid_window_seconds", 15))
            threshold = int(config.get("raid_join_threshold", 6))
            bucket = self._join_buckets[guild_id]
            bucket.append(ts)
            while bucket and ts - bucket[0] > window:
                bucket.popleft()
            if len(bucket) >= threshold:
                matches.append(
                    AutoModMatch(
                        "raid_detection",
                        f"Possible raid: {len(bucket)} joins within {window}s.",
                        delete_message=False,
                    )
                )

        return matches

    @staticmethod
    def is_exempt(member: discord.Member, channel_id: int, config: dict[str, Any]) -> bool:
        """Check if a member or channel is exempt from AutoMod."""
        if member.bot:
            return True
        if member.id == member.guild.owner_id or member.guild_permissions.administrator:
            return True
        ignored_channels = {int(c) for c in config.get("ignored_channels", [])}
        if channel_id in ignored_channels:
            return True
        ignored_roles = {int(r) for r in config.get("ignored_roles", [])}
        if any(role.id in ignored_roles for role in member.roles):
            return True
        return False
