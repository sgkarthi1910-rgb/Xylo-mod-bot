"""Intelligent automatic moderation detection engine across 6 protection modules."""

from __future__ import annotations

import hashlib
import re
import time
import unicodedata
from collections import Counter, defaultdict, deque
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

# Abuse / Threat / Phishing heuristics
_THREAT_RE = re.compile(
    r"\b(?:kill yourself|kys|i will (?:kill|hurt|dox|swat) you|doxx?ing you|swat you)\b",
    re.IGNORECASE,
)
_HARASSMENT_RE = re.compile(
    r"\b(?:worthless|subhuman|go die|trash human|loser)\b",
    re.IGNORECASE,
)
_PHISHING_KEYWORDS = ("nitro", "free-nitro", "steam-gift", "airdrop", "claim-reward", "verify-wallet")

DEFAULT_SUSPICIOUS_TLDS = {".ru", ".tk", ".ml", ".ga", ".cf", ".gq", ".xyz", ".top", ".click"}
DEFAULT_SHORTENERS = {"bit.ly", "tinyurl.com", "t.co", "rb.gy", "is.gd", "cutt.ly", "grabify.link", "iplogger.org"}

SENSITIVITY_MULTIPLIER = {
    "low": 1.35,      # Higher thresholds = fewer triggers
    "medium": 1.0,    # Default balanced
    "high": 0.7,      # Lower thresholds = stricter detection
}


@dataclass(frozen=True)
class AutoModMatch:
    """Represents a triggered AutoMod rule with scoring metadata."""

    rule_name: str
    details: str
    category: str = "spam"
    severity: str = "medium"
    confidence: float = 0.9
    evidence: str = ""
    delete_message: bool = True
    incident_hash: str = ""
    violation_count: int = 1
    detected_terms: tuple[str, ...] = ()


_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff\u00ad]")
_HOMOGLYPH_MAP = str.maketrans({
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "х": "x", "у": "y", "і": "i", "к": "k", "м": "m", "т": "t",
    "α": "a", "β": "b", "ε": "e", "ι": "i", "κ": "k", "ο": "o", "ρ": "p", "τ": "t", "υ": "y", "χ": "x",
    "0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s",
})


def _make_hash(*parts: object) -> str:
    raw = "|".join(str(p) for p in parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


class AutoModService:
    """Stateful sliding-window and content-based AutoMod analyzer."""

    def __init__(self) -> None:
        self._spam_buckets: dict[tuple[int, int], deque[float]] = defaultdict(deque)
        self._flood_buckets: dict[tuple[int, int], deque[float]] = defaultdict(deque)
        self._recent_messages: dict[tuple[int, int], deque[tuple[float, str]]] = defaultdict(deque)
        self._promo_links: dict[tuple[int, int], deque[tuple[float, str]]] = defaultdict(deque)
        self._coordinated_spam: dict[int, deque[tuple[float, int, str]]] = defaultdict(deque)
        self._join_buckets: dict[int, deque[tuple[float, bool, float]]] = defaultdict(deque)
        self._blacklist_cache: dict[
            int, tuple[tuple[str, ...], list[tuple[str, re.Pattern[str], Optional[re.Pattern[str]]]]]
        ] = {}

    def invalidate_blacklist_cache(self, guild_id: int) -> None:
        self._blacklist_cache.pop(guild_id, None)

    @staticmethod
    def normalize_text(text: str, apply_lookalikes: bool = False) -> str:
        cleaned = unicodedata.normalize("NFKC", text or "")
        cleaned = _ZERO_WIDTH_RE.sub("", cleaned).lower()
        if apply_lookalikes:
            cleaned = cleaned.translate(_HOMOGLYPH_MAP)
        return re.sub(r"\s+", " ", cleaned).strip()

    @classmethod
    def _compile_blacklist_term(
        cls, raw_term: str
    ) -> Optional[tuple[str, re.Pattern[str], Optional[re.Pattern[str]]]]:
        norm = cls.normalize_text(raw_term, apply_lookalikes=False)
        if not norm:
            return None

        parts = norm.split(" ")
        if len(parts) > 1:
            # Multi-word phrase: allow spaces/punctuation between words, strict outer word boundaries
            joined = r"[\s\-_.,!?;:*]+".join(re.escape(p) for p in parts)
            primary = re.compile(rf"(?<![a-z0-9]){joined}(?![a-z0-9])", re.IGNORECASE)
            return (norm, primary, None)

        # Single word: strict alphanumeric boundaries
        primary = re.compile(rf"(?<![a-z0-9]){re.escape(norm)}(?![a-z0-9])", re.IGNORECASE)

        # Anti-bypass pattern for >=4-char single words: repeated chars + inserted punctuation/spaces
        bypass: Optional[re.Pattern[str]] = None
        alnum_norm = cls.normalize_text(norm, apply_lookalikes=True)
        if len(alnum_norm) >= 4 and alnum_norm.isalnum():
            char_exprs = [f"{re.escape(ch)}+" for ch in alnum_norm]
            bypass_body = r"[\s._\-*|/\\~]*".join(char_exprs)
            bypass = re.compile(rf"(?<![a-z0-9]){bypass_body}(?![a-z0-9])", re.IGNORECASE)

        return (norm, primary, bypass)

    def _get_compiled_blacklist(
        self, guild_id: int, words: list[str]
    ) -> list[tuple[str, re.Pattern[str], Optional[re.Pattern[str]]]]:
        unique_sorted = tuple(sorted({self.normalize_text(str(w)) for w in words if str(w).strip()}, key=lambda s: (-len(s), s)))
        cached = self._blacklist_cache.get(guild_id)
        if cached is not None and cached[0] == unique_sorted:
            return cached[1]

        compiled: list[tuple[str, re.Pattern[str], Optional[re.Pattern[str]]]] = []
        for term in unique_sorted:
            item = self._compile_blacklist_term(term)
            if item is not None:
                compiled.append(item)
        self._blacklist_cache[guild_id] = (unique_sorted, compiled)
        return compiled

    def detect_blacklist_violations(
        self, guild_id: int, content: str, words: list[str]
    ) -> list[str]:
        """Return every detected blacklist term occurrence in content (longest-first, no false positives)."""
        if not content or not words:
            return []

        compiled = self._get_compiled_blacklist(guild_id, words)
        if not compiled:
            return []

        norm_plain = self.normalize_text(content, apply_lookalikes=False)
        norm_lookalike = self.normalize_text(content, apply_lookalikes=True)

        # Track consumed character spans so multi-word phrases aren't double-counted by sub-words
        consumed_plain: list[tuple[int, int]] = []
        detected: list[str] = []

        def _overlaps(span: tuple[int, int], spans: list[tuple[int, int]]) -> bool:
            s, e = span
            return any(not (e <= cs or s >= ce) for cs, ce in spans)

        for term, primary_re, _ in compiled:
            for m in primary_re.finditer(norm_plain):
                sp = m.span()
                if not _overlaps(sp, consumed_plain):
                    consumed_plain.append(sp)
                    detected.append(term)

        # Pass 2: Anti-bypass (lookalikes, repeated chars, inserted punctuation/spaces) on remaining spans
        for term, _, bypass_re in compiled:
            if bypass_re is None:
                continue
            for m in bypass_re.finditer(norm_lookalike):
                sp = m.span()
                if not _overlaps(sp, consumed_plain):
                    consumed_plain.append(sp)
                    detected.append(term)

        return detected

    @staticmethod
    def _scaled(base: int, sensitivity: str, minimum: int = 2) -> int:
        mult = SENSITIVITY_MULTIPLIER.get(sensitivity.lower(), 1.0)
        return max(minimum, round(base * mult))

    def check_message_rules(
        self,
        guild_id: int,
        user_id: int,
        content: str,
        mention_count: int,
        config: dict[str, Any],
        role_mention_count: int = 0,
        mention_everyone: bool = False,
        blocked_words: Optional[list[str]] = None,
        blocked_domains: Optional[list[str]] = None,
        now: Optional[float] = None,
    ) -> Optional[AutoModMatch]:
        """Run all enabled message-level AutoMod checks and return the highest-priority match."""
        if not config.get("enabled", 1):
            return None

        ts = now if now is not None else time.monotonic()
        key = (guild_id, user_id)
        sensitivity = str(config.get("sensitivity", "medium")).lower()
        evidence = content[:250] if content else ""

        # E. Anti-Abuse: Threats & Harassment (check high-severity abuse first)
        if config.get("anti_abuse", 1):
            if _THREAT_RE.search(content):
                return AutoModMatch(
                    rule_name="threat_detection",
                    category="abuse",
                    severity="critical",
                    confidence=0.95,
                    details="Detected threatening or self-harm encouragement language.",
                    evidence=evidence,
                    incident_hash=_make_hash(guild_id, user_id, "threat", content[:60]),
                )
            if _HARASSMENT_RE.search(content):
                return AutoModMatch(
                    rule_name="harassment_detection",
                    category="abuse",
                    severity="high",
                    confidence=0.75,
                    details="Detected potential harassment or abusive language.",
                    evidence=evidence,
                    incident_hash=_make_hash(guild_id, user_id, "harass", content[:60]),
                )

        # E. Bad-word filtering (from config list + blocked_items table)
        if config.get("bad_words", 1):
            words = list(config.get("bad_words_list", []))
            if blocked_words:
                words.extend(blocked_words)
            if words:
                detected = self.detect_blacklist_violations(guild_id, content, words)
                if detected:
                    counts = Counter(detected)
                    summary_terms = ", ".join(
                        f"{term} (x{cnt})" if cnt > 1 else term
                        for term, cnt in counts.items()
                    )
                    total_hits = len(detected)
                    return AutoModMatch(
                        rule_name="bad_words",
                        category="abuse",
                        severity="medium" if total_hits == 1 else "high",
                        confidence=0.98,
                        details=f"Detected {total_hits} blacklist violation(s): {summary_terms}.",
                        evidence=evidence,
                        incident_hash=_make_hash(guild_id, user_id, "bad_word", content[:120], total_hits),
                        violation_count=total_hits,
                        detected_terms=tuple(detected),
                    )

        # C. Anti-Link: Discord invite links
        if config.get("invite_links", 1) and _INVITE_RE.search(content):
            return AutoModMatch(
                rule_name="invite_links",
                category="links",
                severity="medium",
                confidence=0.99,
                details="Unauthorized Discord invite link.",
                evidence=evidence,
                incident_hash=_make_hash(guild_id, user_id, "invite"),
            )

        # C. Anti-Link: Phishing, malicious blocklist, shorteners, suspicious TLDs, repeated promo links
        if config.get("suspicious_links", 1):
            allowed = {d.lower().lstrip(".") for d in config.get("allowed_domains", [])}
            blocked_dom_set = {d.lower().lstrip(".") for d in (blocked_domains or [])}
            urls = _URL_RE.findall(content)
            for url in urls:
                host = (urlparse(url).hostname or "").lower()
                if not host:
                    continue
                if any(host == a or host.endswith(f".{a}") for a in allowed):
                    continue
                if any(host == b or host.endswith(f".{b}") for b in blocked_dom_set):
                    return AutoModMatch(
                        rule_name="malicious_domain",
                        category="links",
                        severity="critical",
                        confidence=0.99,
                        details=f"Blocked malicious domain (`{host}`).",
                        evidence=evidence,
                        incident_hash=_make_hash(guild_id, user_id, "domain", host),
                    )
                if any(kw in url.lower() for kw in _PHISHING_KEYWORDS) and host not in allowed:
                    return AutoModMatch(
                        rule_name="phishing_link",
                        category="links",
                        severity="high",
                        confidence=0.88,
                        details=f"Potential phishing link pattern (`{host}`).",
                        evidence=evidence,
                        incident_hash=_make_hash(guild_id, user_id, "phishing", host),
                    )
                if host in DEFAULT_SHORTENERS or any(host.endswith(tld) for tld in DEFAULT_SUSPICIOUS_TLDS):
                    return AutoModMatch(
                        rule_name="suspicious_links",
                        category="links",
                        severity="medium",
                        confidence=0.85,
                        details=f"Suspicious or shortened link detected (`{host}`).",
                        evidence=evidence,
                        incident_hash=_make_hash(guild_id, user_id, "sus_link", host),
                    )
                # Repeated promotional links
                promo_bucket = self._promo_links[key]
                promo_bucket.append((ts, host))
                while promo_bucket and ts - promo_bucket[0][0] > 120:
                    promo_bucket.popleft()
                if sum(1 for _, h in promo_bucket if h == host) >= 3:
                    return AutoModMatch(
                        rule_name="repeated_promo_links",
                        category="links",
                        severity="medium",
                        confidence=0.90,
                        details=f"Repeated promotional link (`{host}`).",
                        evidence=evidence,
                        incident_hash=_make_hash(guild_id, user_id, "promo", host),
                    )

        # D. Anti-Mention Spam
        if config.get("mention_spam", 1):
            if mention_everyone:
                return AutoModMatch(
                    rule_name="everyone_here_abuse",
                    category="mentions",
                    severity="high",
                    confidence=0.95,
                    details="Attempted @everyone / @here mass mention.",
                    evidence=evidence,
                    incident_hash=_make_hash(guild_id, user_id, "everyone"),
                )
            limit = self._scaled(int(config.get("mention_limit", 5)), sensitivity, minimum=3)
            if mention_count >= limit or role_mention_count >= 3:
                return AutoModMatch(
                    rule_name="mention_spam",
                    category="mentions",
                    severity="high",
                    confidence=0.95,
                    details=f"Excessive mentions ({mention_count} total, {role_mention_count} roles).",
                    evidence=evidence,
                    incident_hash=_make_hash(guild_id, user_id, "mentions"),
                )

        # A. Anti-Spam (rapid consecutive messages)
        if config.get("anti_spam", 1):
            window = int(config.get("spam_window_seconds", 5))
            threshold = self._scaled(int(config.get("spam_threshold", 5)), sensitivity, minimum=3)
            bucket = self._spam_buckets[key]
            bucket.append(ts)
            while bucket and ts - bucket[0] > window:
                bucket.popleft()
            if len(bucket) >= threshold:
                return AutoModMatch(
                    rule_name="anti_spam",
                    category="spam",
                    severity="medium",
                    confidence=0.92,
                    details=f"Sent {len(bucket)} messages within {window}s.",
                    evidence=evidence,
                    incident_hash=_make_hash(guild_id, user_id, "spam", int(ts // window)),
                )

        # A. Anti-Flood (unusual message frequency over wider window)
        if config.get("anti_flood", 1):
            window = int(config.get("flood_window_seconds", 10))
            threshold = self._scaled(int(config.get("flood_threshold", 8)), sensitivity, minimum=4)
            bucket = self._flood_buckets[key]
            bucket.append(ts)
            while bucket and ts - bucket[0] > window:
                bucket.popleft()
            if len(bucket) >= threshold:
                return AutoModMatch(
                    rule_name="anti_flood",
                    category="spam",
                    severity="medium",
                    confidence=0.90,
                    details=f"Flooded {len(bucket)} messages within {window}s.",
                    evidence=evidence,
                    incident_hash=_make_hash(guild_id, user_id, "flood", int(ts // window)),
                )

        # A. Duplicate message detection + B. Coordinated spam across users
        normalized = " ".join(content.lower().split())
        if len(normalized) >= 6:
            if config.get("duplicate_detection", 1):
                recent = self._recent_messages[key]
                recent.append((ts, normalized))
                while recent and ts - recent[0][0] > 30:
                    recent.popleft()
                if sum(1 for _, msg in recent if msg == normalized) >= 3:
                    return AutoModMatch(
                        rule_name="duplicate_detection",
                        category="spam",
                        severity="medium",
                        confidence=0.95,
                        details="Repeated identical message multiple times.",
                        evidence=evidence,
                        incident_hash=_make_hash(guild_id, user_id, "dup", normalized[:40]),
                    )

            if config.get("raid_detection", 1):
                coord = self._coordinated_spam[guild_id]
                coord.append((ts, user_id, normalized))
                while coord and ts - coord[0][0] > 20:
                    coord.popleft()
                distinct_users = {uid for _, uid, msg in coord if msg == normalized}
                if len(distinct_users) >= 3:
                    return AutoModMatch(
                        rule_name="coordinated_spam",
                        category="raid",
                        severity="high",
                        confidence=0.90,
                        details=f"Coordinated identical message across {len(distinct_users)} users.",
                        evidence=evidence,
                        incident_hash=_make_hash(guild_id, "coord", normalized[:40]),
                    )

        # A. Mass emoji spam
        if config.get("emoji_spam", 1):
            limit = self._scaled(int(config.get("emoji_limit", 8)), sensitivity, minimum=4)
            emoji_count = len(_CUSTOM_EMOJI_RE.findall(content)) + len(
                _UNICODE_EMOJI_RE.findall(content)
            )
            if emoji_count >= limit:
                return AutoModMatch(
                    rule_name="emoji_spam",
                    category="spam",
                    severity="low",
                    confidence=0.90,
                    details=f"Excessive emojis ({emoji_count} >= {limit}).",
                    evidence=evidence,
                    incident_hash=_make_hash(guild_id, user_id, "emoji"),
                )

        # A. Excessive capital letters
        if config.get("excessive_caps", 1):
            min_len = int(config.get("caps_min_length", 10))
            max_pct = int(config.get("caps_percentage", 75))
            letters = [ch for ch in content if ch.isalpha()]
            if len(letters) >= min_len:
                upper_count = sum(1 for ch in letters if ch.isupper())
                pct = (upper_count * 100) / len(letters)
                if pct >= max_pct:
                    return AutoModMatch(
                        rule_name="excessive_caps",
                        category="spam",
                        severity="low",
                        confidence=0.85,
                        details=f"Excessive capital letters ({pct:.0f}%).",
                        evidence=evidence,
                        incident_hash=_make_hash(guild_id, user_id, "caps"),
                    )

        # A. Repeated characters
        if config.get("repeated_chars", 1):
            limit = self._scaled(int(config.get("repeated_char_limit", 6)), sensitivity, minimum=4)
            for match in _REPEATED_CHAR_RE.finditer(content):
                if len(match.group(0)) >= limit:
                    return AutoModMatch(
                        rule_name="repeated_chars",
                        category="spam",
                        severity="low",
                        confidence=0.88,
                        details=f"Excessive repeated characters (`{match.group(0)[:10]}`).",
                        evidence=evidence,
                        incident_hash=_make_hash(guild_id, user_id, "repchar"),
                    )

        return None

    def check_member_join(
        self,
        guild_id: int,
        account_created_at: datetime,
        config: dict[str, Any],
        is_bot: bool = False,
        display_name: str = "",
        protected_names: Optional[list[str]] = None,
        now_dt: Optional[datetime] = None,
        now_mono: Optional[float] = None,
    ) -> list[AutoModMatch]:
        """Evaluate new-account protection, impersonation, mass-bot join, and raid spikes."""
        if not config.get("enabled", 1):
            return []

        matches: list[AutoModMatch] = []
        current_dt = now_dt or datetime.now(timezone.utc)
        ts = now_mono if now_mono is not None else time.monotonic()
        created_ts = account_created_at.timestamp()

        if config.get("new_account_protection", 1):
            min_hours = int(config.get("min_account_age_hours", 24))
            age_hours = (current_dt - account_created_at).total_seconds() / 3600.0
            if age_hours < min_hours:
                matches.append(
                    AutoModMatch(
                        rule_name="new_account_protection",
                        category="account",
                        severity="medium",
                        confidence=0.95,
                        details=f"Account age is {age_hours:.1f}h (minimum required: {min_hours}h).",
                        delete_message=False,
                    )
                )

        if config.get("impersonation_protection", 1) and display_name and protected_names:
            lower_name = display_name.strip().lower()
            for pname in protected_names:
                p = pname.strip().lower()
                if p and len(p) >= 3 and (lower_name == p or p in lower_name):
                    matches.append(
                        AutoModMatch(
                            rule_name="impersonation_attempt",
                            category="account",
                            severity="high",
                            confidence=0.80,
                            details=f"Display name `{display_name}` resembles protected staff/bot name `{pname}`.",
                            delete_message=False,
                        )
                    )
                    break

        if config.get("raid_detection", 1) or config.get("mass_bot_join", 1):
            window = int(config.get("raid_window_seconds", 15))
            threshold = int(config.get("raid_join_threshold", 6))
            bucket = self._join_buckets[guild_id]
            bucket.append((ts, is_bot, created_ts))
            while bucket and ts - bucket[0][0] > window:
                bucket.popleft()

            if config.get("mass_bot_join", 1):
                bot_joins = sum(1 for _, b, _ in bucket if b)
                if bot_joins >= 3:
                    matches.append(
                        AutoModMatch(
                            rule_name="mass_bot_join",
                            category="raid",
                            severity="critical",
                            confidence=0.96,
                            details=f"Mass bot joining detected: {bot_joins} bots within {window}s.",
                            delete_message=False,
                        )
                    )

            if config.get("raid_detection", 1) and len(bucket) >= threshold:
                matches.append(
                    AutoModMatch(
                        rule_name="raid_detection",
                        category="raid",
                        severity="critical",
                        confidence=0.94,
                        details=f"Join spike detected: {len(bucket)} joins within {window}s.",
                        delete_message=False,
                    )
                )

        return matches

    @staticmethod
    def is_exempt(
        member: discord.Member,
        channel_id: int,
        config: dict[str, Any],
        is_whitelisted_member: bool = False,
    ) -> bool:
        """Check if a member or channel is exempt from AutoMod."""
        if member.bot or is_whitelisted_member:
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
