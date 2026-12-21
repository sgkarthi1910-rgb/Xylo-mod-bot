"""Root-level entry point wrapper delegating to bot/main.py for hosting panels."""

from __future__ import annotations

import asyncio
import glob
import importlib.util
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
BOT_DIR = ROOT_DIR / "bot"


def _ensure_site_packages() -> None:
    """Include local .venv or user site-packages when panels launch system python."""
    try:
        import discord  # noqa: F401
        return
    except ImportError:
        pass

    candidates = [
        str(p)
        for base in (ROOT_DIR, ROOT_DIR.parent, Path.home() / ".local")
        for p in glob.glob(str(base / ".venv" / "lib" / "python*" / "site-packages"))
        + glob.glob(str(base / "lib" / "python*" / "site-packages"))
    ]
    for site_dir in candidates:
        if site_dir not in sys.path:
            sys.path.insert(0, site_dir)


_ensure_site_packages()
if str(BOT_DIR) not in sys.path:
    sys.path.insert(0, str(BOT_DIR))

_spec = importlib.util.spec_from_file_location("bot_main", BOT_DIR / "main.py")
if _spec is None or _spec.loader is None:
    raise RuntimeError(f"Could not locate bot entry point at {BOT_DIR / 'main.py'}")
_bot_main = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_bot_main)

main = _bot_main.main

if __name__ == "__main__":
    asyncio.run(main())
