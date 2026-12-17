"""The link downloader (services/media_link.py): yt-dlp and the Deno it needs for YouTube, in an
environment of their own, `<data_dir>/media/venv`.

Unlike Phonon (phonon_install.py) these are NOT pinned: sites, YouTube above all, change what
yt-dlp has to do every few weeks, and a pinned yt-dlp stops working between our releases. So the
install takes the latest `yt-dlp[default]` (with yt-dlp-ejs, the scripts YouTube's challenges are
solved with) and `deno` (denoland's redistribution of the Deno binary on PyPI, which yt-dlp runs
those scripts in), and brings them up to date when they are older than `UPDATE_AFTER`, and once
more when a download fails (media_link.fetch). Corey's call, 2026-12-17.

Neither is imported by the backend: yt-dlp runs as a program, with the environment's bin folder
first on its PATH so it finds that Deno. About 60 MB; removing the folder removes all of it.
uv: the app's bundled one (MNEMOSYNE_UV_BIN), else `uv` on PATH.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

from . import uv_steps
from .phonon_install import uv_binary

logger = logging.getLogger(__name__)

PACKAGES = ["yt-dlp[default]", "deno"]
UPDATE_AFTER = 3 * 24 * 3600.0  # seconds; YouTube breaks old versions within weeks

Report = Callable[[str, float], None]  # message, fraction done

_lock = asyncio.Lock()  # one install or update at a time


def home(data_dir: Path) -> Path:
    return Path(data_dir) / "media"


def _bin(data_dir: Path) -> Path:
    return home(data_dir) / "venv" / "bin"


def program(data_dir: Path) -> Path:
    return _bin(data_dir) / "yt-dlp"


def _stamp(data_dir: Path) -> Path:
    return home(data_dir) / "installed.json"


def _read_stamp(data_dir: Path) -> dict:
    try:
        return json.loads(_stamp(data_dir).read_text())
    except (OSError, ValueError):
        return {}


def installed(data_dir: Path) -> bool:
    return _stamp(data_dir).exists() and program(data_dir).is_file()


def version(data_dir: Path) -> str | None:
    return _read_stamp(data_dir).get("version") if installed(data_dir) else None


def updated_at(data_dir: Path) -> float | None:
    """When it was last installed or brought up to date (seconds since the epoch)."""
    at = _read_stamp(data_dir).get("updated_at")
    return float(at) if isinstance(at, (int, float)) and installed(data_dir) else None


def stale(data_dir: Path, now: float | None = None) -> bool:
    at = updated_at(data_dir)
    return at is None or (now or time.time()) - at > UPDATE_AFTER


def installable() -> bool:
    return uv_binary() is not None


def size_bytes(data_dir: Path) -> int:
    root = home(data_dir)
    if not root.exists():
        return 0
    return sum(f.stat().st_size for f in root.rglob("*") if f.is_file() and not f.is_symlink())


def env(data_dir: Path) -> dict[str, str]:
    """For running yt-dlp: its environment's bin folder (Deno) first on PATH."""
    path = os.pathsep.join([str(_bin(data_dir)), os.environ.get("PATH", "")])
    return {**os.environ, "PATH": path, "PYTHONNOUSERSITE": "1"}


def _read_version(data_dir: Path) -> str:
    out = subprocess.run(
        [str(program(data_dir)), "--version"],
        capture_output=True,
        text=True,
        timeout=60,
        env=env(data_dir),
    )
    if out.returncode != 0:
        raise RuntimeError(f"yt-dlp does not start: {(out.stderr or out.stdout)[-300:]}")
    return out.stdout.strip()


async def install(data_dir: Path, report: Report, uv: str | None = None) -> str:
    """Install, or bring up to date, yt-dlp and Deno; returns yt-dlp's version. Raises with uv's
    last lines on failure (an earlier install stays usable)."""
    uv = uv or uv_binary()
    if uv is None:
        raise RuntimeError("Installing the link downloader needs uv, which was not found")
    async with _lock:
        root = home(data_dir)
        venv = root / "venv"
        python = venv / "bin" / "python"
        root.mkdir(parents=True, exist_ok=True)
        uv_env = uv_steps.uv_env(UV_PYTHON_DOWNLOADS="never", UV_NO_PROGRESS="1", VIRTUAL_ENV="")
        failed = "Installing the link downloader failed"
        if not python.exists():
            report("Making the link downloader's environment", 0.05)
            await uv_steps.run(
                [uv, "venv", "--python", sys.executable, str(venv)], report, 0.05, uv_env, failed
            )
        report("Fetching the latest yt-dlp and Deno", 0.2)
        await uv_steps.run(
            [uv, "pip", "install", "--python", str(python), "--upgrade", *PACKAGES],
            report,
            0.8,
            uv_env,
            failed,
        )
        found = await asyncio.to_thread(_read_version, data_dir)
        _stamp(data_dir).write_text(json.dumps({"version": found, "updated_at": time.time()}))
        report(f"yt-dlp {found} is ready", 1.0)
        logger.info("Link downloader: yt-dlp %s in %s", found, root)
        return found


async def ensure(data_dir: Path, report: Report, *, update: bool = False) -> bool:
    """Installed and recent enough before a download: installs it when missing, updates it when
    stale (or `update`). An update that fails keeps the version there is. True when it changed."""
    if not installed(data_dir):
        report("Installing the link downloader (once, about 60 MB)", 0.02)
        await install(data_dir, report)
        return True
    if not (update or stale(data_dir)):
        return False
    before = version(data_dir)
    try:
        await install(data_dir, report)
    except Exception as e:  # offline, PyPI down: what is installed may still work
        logger.warning("Could not update yt-dlp: %s", e)
        return False
    return version(data_dir) != before


def remove(data_dir: Path) -> None:
    shutil.rmtree(home(data_dir), ignore_errors=True)
