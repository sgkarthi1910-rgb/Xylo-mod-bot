"""Tests for input converters and duration helpers."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bot"))

from utils.converters import format_duration, parse_duration, parse_user_ids, sanitize_reason


def test_parse_duration_variants() -> None:
    assert parse_duration("30s") == 30
    assert parse_duration("10m") == 600
    assert parse_duration("2h") == 7200
    assert parse_duration("1d 12h") == 86400 + 43200
    assert parse_duration("1w") == 604800


def test_parse_duration_invalid_and_bounds() -> None:
    with pytest.raises(ValueError):
        parse_duration("")
    with pytest.raises(ValueError):
        parse_duration("0s")
    with pytest.raises(ValueError):
        parse_duration("10x")
    with pytest.raises(ValueError):
        parse_duration("30d", max_seconds=28 * 86400)


def test_format_duration() -> None:
    assert format_duration(None) == "Permanent"
    assert format_duration(3661) == "1h 1m 1s"


def test_parse_user_ids() -> None:
    raw = "<@123456789012345678>, <@!987654321098765432> 123456789012345678 555555555555555555"
    assert parse_user_ids(raw) == [
        123456789012345678,
        987654321098765432,
        555555555555555555,
    ]


def test_sanitize_reason() -> None:
    assert sanitize_reason(None) == "No reason provided."
    assert sanitize_reason("  too   many   spaces  ") == "too many spaces"
    long_text = "a" * 600
    assert len(sanitize_reason(long_text)) == 500
