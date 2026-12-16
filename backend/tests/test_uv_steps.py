"""uv steps of the installs into their own environments (services/uv_steps.py): network failures
run the step again, anything else fails at once, and the download settings yield to the person's."""

import sys

import pytest

from mnemosyne.services import uv_steps

# Fails the first FAKE_FAILS runs with FAKE_ERROR (counted in a file beside it), then works.
FAKE = """\
#!{python}
import os, sys
count = sys.argv[0] + ".count"
n = int(open(count).read()) if os.path.exists(count) else 0
open(count, "w").write(str(n + 1))
if n < int(os.environ["FAKE_FAILS"]):
    print("Resolved 60 packages")
    print(os.environ["FAKE_ERROR"]); sys.exit(2)
print("Installed 60 packages")
"""

TIMEOUT = (
    "error: Failed to fetch: `https://pypi.nvidia.com/nvidia-cusparse-cu12/x.whl` "
    "Caused by: error sending request for url Caused by: operation timed out"
)


@pytest.fixture
def fake(tmp_path, monkeypatch):
    path = tmp_path / "uv"
    path.write_text(FAKE.format(python=sys.executable))
    path.chmod(0o755)
    monkeypatch.setattr(uv_steps, "RETRY_DELAYS", (0.0, 0.0))
    return path


def _runs(fake) -> int:
    return int((fake.parent / "uv.count").read_text())


async def _run(fake, fails: int, error: str, seen: list[str]) -> None:
    env = uv_steps.uv_env(FAKE_FAILS=str(fails), FAKE_ERROR=error)
    await uv_steps.run([str(fake)], lambda m, f: seen.append(m), 0.5, env, "Installing X failed")


@pytest.mark.anyio
async def test_a_timed_out_download_is_tried_again(fake):
    seen: list[str] = []
    await _run(fake, 2, TIMEOUT, seen)
    assert _runs(fake) == 3
    assert "The download was interrupted; trying again (2 of 3)" in seen
    assert "The download was interrupted; trying again (3 of 3)" in seen
    assert seen[-1] == "Installed 60 packages"


@pytest.mark.anyio
async def test_three_failures_give_up_with_uvs_words(fake):
    with pytest.raises(RuntimeError, match="^Installing X failed: .*operation timed out"):
        await _run(fake, 3, TIMEOUT, [])
    assert _runs(fake) == 3


@pytest.mark.anyio
@pytest.mark.parametrize(
    "error",
    [
        "error: Hash mismatch for `torch==2.8.0` (failed to download)",
        "error: No solution found when resolving dependencies",
    ],
)
async def test_other_failures_are_not_retried(fake, error):
    with pytest.raises(RuntimeError, match="Installing X failed"):
        await _run(fake, 1, error, [])
    assert _runs(fake) == 1


def test_fewer_downloads_at_once_and_a_longer_wait_unless_set(monkeypatch):
    monkeypatch.delenv("UV_HTTP_TIMEOUT", raising=False)
    monkeypatch.setenv("UV_CONCURRENT_DOWNLOADS", "16")
    env = uv_steps.uv_env(UV_NO_PROGRESS="1")
    assert env["UV_HTTP_TIMEOUT"] == "300" and env["UV_HTTP_RETRIES"] == "5"
    assert env["UV_CONCURRENT_DOWNLOADS"] == "16"  # the person's own setting wins
    assert env["UV_NO_PROGRESS"] == "1"


def test_uv_never_reads_a_config_file(monkeypatch):
    """A distribution's /etc/uv/uv.toml can carry settings our bundled uv cannot parse (Fedora's
    `system-certs`, which broke every install in 0.37.0): every install runs without one."""
    monkeypatch.delenv("UV_NO_CONFIG", raising=False)
    assert uv_steps.uv_env()["UV_NO_CONFIG"] == "1"
