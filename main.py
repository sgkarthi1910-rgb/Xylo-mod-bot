"""Root-level entry point wrapper delegating to bot/main.py for hosting panels."""

from __future__ import annotations

import asyncio
import glob
import importlib
import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
BOT_DIR = ROOT_DIR / "bot"


def _ensure_site_packages() -> None:
    """Locate or install runtime packages when hosting panels isolate install/run environments."""
    try:
        import discord  # noqa: F401
        return
    except ImportError:
        pass

    search_roots = [ROOT_DIR, ROOT_DIR.parent, Path("/app"), Path.home(), Path("/usr/local")]
    candidates: list[str] = []
    for base in search_roots:
        for pattern in (
            ".venv/lib/python*/site-packages",
            "venv/lib/python*/site-packages",
            ".local/lib/python*/site-packages",
            "lib/python*/site-packages",
            "lib/python*/dist-packages",
        ):
            candidates.extend(glob.glob(str(base / pattern)))

    for site_dir in candidates:
        if site_dir not in sys.path:
            sys.path.insert(0, site_dir)

    importlib.invalidate_caches()
    try:
        import discord  # noqa: F401
        return
    except ImportError:
        pass

    req_file = ROOT_DIR / "requirements.txt"
    if req_file.exists():
        print("[Bootstrap] Installing missing runtime dependencies...", flush=True)
        for extra_flag in (["--break-system-packages"], ["--user"], []):
            try:
                subprocess.check_call(
                    [sys.executable, "-m", "pip", "install", "--no-cache-dir", *extra_flag, "-r", str(req_file)]
                )
                importlib.invalidate_caches()
                import discord  # noqa: F401
                return
            except Exception:
                continue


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
