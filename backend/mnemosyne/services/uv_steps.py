"""Running uv for the installs into their own environments (phonon_install.py, tts_install.py).

Those installs fetch gigabytes (a CUDA torch pulls ~2.5 GB of NVIDIA wheels from pypi.nvidia.com).
uv's defaults (50 downloads at once, 30 s without a byte = failure) made one of them time out on a
busy home connection (2026-12-02), so the environment asks for fewer downloads at once, a longer
wait and more retries (a setting of the person's own wins), and a step that still fails on the
network is run again: uv's cache keeps the wheels that finished, so a second run fetches only the
rest. Anything else (a hash mismatch, a resolver error) fails at once.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable

Report = Callable[[str, float], None]  # message, fraction done

NETWORK_DEFAULTS = {
    "UV_CONCURRENT_DOWNLOADS": "4",
    "UV_HTTP_TIMEOUT": "300",
    "UV_HTTP_RETRIES": "5",
}
# Lines of uv's that mean the network let it down, not the pins.
NETWORK_ERRORS = (
    "operation timed out",
    "error sending request",
    "failed to fetch",
    "failed to download",
    "connection reset",
    "connection closed",
    "connection refused",
    "dns error",
)
NOT_NETWORK = ("hash mismatch", "no solution found", "unsatisfiable")
RETRY_DELAYS = (5.0, 30.0)  # before the second and third run


def uv_env(**extra: str) -> dict[str, str]:
    """os.environ with the download settings above (unless set already) and `extra` on top.
    Never a uv.toml: a distribution's /etc/uv/uv.toml follows the system uv's version and can
    hold settings the bundled uv refuses to parse (Fedora's `system-certs`, 2026-12-16), and our
    installs pin everything they need."""
    return {**NETWORK_DEFAULTS, **os.environ, "UV_NO_CONFIG": "1", **extra}


def network_failure(lines: list[str]) -> bool:
    text = " ".join(lines).lower()
    return any(e in text for e in NETWORK_ERRORS) and not any(e in text for e in NOT_NETWORK)


async def _once(args: list[str], report: Report, done: float, env: dict[str, str]) -> list[str]:
    """Run once; [] when it worked, else uv's last lines."""
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        stdin=asyncio.subprocess.DEVNULL,
        env=env,
    )
    assert proc.stdout is not None
    tail: list[str] = []
    async for raw in proc.stdout:
        line = raw.decode(errors="replace").strip()
        if line:
            tail = (tail + [line])[-20:]
            report(line[:200], done)
    return [] if await proc.wait() == 0 else (tail or ["uv stopped without saying why"])


async def run(
    args: list[str], report: Report, done: float, env: dict[str, str], failed: str
) -> None:
    """Run a uv step, passing its output lines on as progress messages. A network failure runs it
    again (len(RETRY_DELAYS) more times); the last failure raises `failed: <uv's last lines>`."""
    for attempt in range(len(RETRY_DELAYS) + 1):
        tail = await _once(args, report, done, env)
        if not tail:
            return
        if attempt == len(RETRY_DELAYS) or not network_failure(tail):
            break
        report(
            f"The download was interrupted; trying again ({attempt + 2} of "
            f"{len(RETRY_DELAYS) + 1})",
            done,
        )
        await asyncio.sleep(RETRY_DELAYS[attempt])
    raise RuntimeError(f"{failed}: " + " | ".join(tail[-5:]))
