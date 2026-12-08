"""The virtual microphone: "make it the default microphone" (wpctl, stubbed) and the shell's
token-free on/off route. Nothing here touches the machine's PipeWire."""

import stat
import subprocess

import pytest

from mnemosyne.api import auth
from mnemosyne.audio import echo_cancel as ec
from mnemosyne.audio.echo_cancel import EchoCancelManager

MIC = "alsa_input.usb-mic"
NODES = {ec.SOURCE_NODE: 146, MIC: 52, "alsa_input.other": 60}


class FakeWire:
    """wpctl and pw-dump as far as the manager asks: the default source and set-default."""

    def __init__(self, default: str | None = MIC):
        self.default = default
        self.calls: list[list[str]] = []
        self.fail_set = False

    def run(self, cmd, **_kw):
        self.calls.append(list(cmd))
        if cmd[:2] == ["wpctl", "inspect"]:
            if self.default is None:
                return subprocess.CompletedProcess(cmd, 1, "", "no default")
            out = f'id 52, type PipeWire:Interface:Node\n  * node.name = "{self.default}"\n'
            return subprocess.CompletedProcess(cmd, 0, out, "")
        if cmd[:2] == ["wpctl", "set-default"]:
            if self.fail_set:
                return subprocess.CompletedProcess(cmd, 1, "", "nope")
            node = int(cmd[2])
            self.default = next(n for n, i in NODES.items() if i == node)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[:1] == ["pw-dump"]:  # the device list beside the status
            return subprocess.CompletedProcess(cmd, 0, "[]", "")
        raise AssertionError(f"unexpected command {cmd}")

    def sets(self) -> list[int]:
        return [int(c[2]) for c in self.calls if c[:2] == ["wpctl", "set-default"]]


@pytest.fixture
def wire(tmp_path, monkeypatch):
    log = tmp_path / "pwcli.log"
    script = tmp_path / "pw-cli"
    script.write_text(f"#!/bin/bash\ncat >> {log}\nwhile true; do sleep 1; done\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(ec, "MODULE_PATHS", (str(script),))
    monkeypatch.setattr(ec.shutil, "which", lambda name: str(script))
    monkeypatch.setattr(
        ec, "find_source_node", lambda node_name=ec.SOURCE_NODE: NODES.get(node_name)
    )
    fake = FakeWire()
    monkeypatch.setattr(ec.subprocess, "run", fake.run)
    fake.script, fake.log = script, log
    return fake


pytestmark = pytest.mark.linux_only("PipeWire virtual source; a Mac has none")


@pytest.mark.anyio
async def test_default_taken_and_given_back(wire):
    m = EchoCancelManager(pw_cli=str(wire.script))
    st = await m.start(make_default=True)
    assert st.active and st.is_default and st.previous_default == MIC
    assert wire.default == ec.SOURCE_NODE and wire.sets() == [146]
    # Without a chosen mic the capture is pinned to the default from before (never to ours).
    assert f'target.object = "{MIC}"' in wire.log.read_text()
    assert st.listening_to == MIC and st.mic is None
    await m.stop()
    assert wire.default == MIC and wire.sets() == [146, 52]
    assert not m.is_default and m.previous_default is None


@pytest.mark.anyio
async def test_off_by_default_never_touches_the_default(wire):
    m = EchoCancelManager(pw_cli=str(wire.script))
    st = await m.start()
    assert st.active and not st.is_default
    await m.stop()
    assert wire.sets() == []
    assert "target.object" not in wire.log.read_text()  # follows the default as before


@pytest.mark.anyio
async def test_a_chosen_mic_is_listened_to_and_the_default_still_restored(wire):
    wire.default = "alsa_input.other"
    m = EchoCancelManager(pw_cli=str(wire.script))
    st = await m.start(mic=MIC, make_default=True)
    assert st.listening_to == MIC and st.previous_default == "alsa_input.other"
    await m.stop()
    assert wire.default == "alsa_input.other"


@pytest.mark.anyio
async def test_a_default_left_on_ours_is_not_the_one_to_restore(wire):
    """After a crash WirePlumber may still name our source; that is never 'the one before'."""
    wire.default = ec.SOURCE_NODE
    m = EchoCancelManager(pw_cli=str(wire.script))
    st = await m.start(make_default=True)
    # No real mic to pin the capture to: following the default would feed on itself.
    assert st.active and not st.is_default and st.default_error
    await m.stop()
    assert wire.sets() == []


@pytest.mark.anyio
async def test_toggling_only_the_default_needs_no_restart(wire):
    m = EchoCancelManager(pw_cli=str(wire.script))
    await m.start(mic=MIC)
    proc = m._proc
    st = await m.start(mic=MIC, make_default=True)
    assert m._proc is proc and st.is_default and wire.default == ec.SOURCE_NODE
    st = await m.start(mic=MIC, make_default=False)
    assert m._proc is proc and not st.is_default and wire.default == MIC
    await m.stop()


@pytest.mark.anyio
async def test_turning_the_default_on_unpinned_restarts_pinned(wire):
    m = EchoCancelManager(pw_cli=str(wire.script))
    await m.start()
    proc = m._proc
    st = await m.start(make_default=True)
    assert m._proc is not proc and st.is_default and m.capture_mic == MIC
    await m.stop()


@pytest.mark.anyio
async def test_set_default_failing_is_reported(wire):
    wire.fail_set = True
    m = EchoCancelManager(pw_cli=str(wire.script))
    st = await m.start(make_default=True)
    assert st.active and not st.is_default and "could not" in st.default_error
    await m.stop()


@pytest.mark.anyio
async def test_previous_default_gone_is_left_to_wireplumber(wire, monkeypatch):
    m = EchoCancelManager(pw_cli=str(wire.script))
    await m.start(make_default=True)
    del NODES[MIC]
    try:
        await m.stop()
    finally:
        NODES[MIC] = 52
    assert wire.sets() == [146]


def test_api_setting_saved_and_reported(client, ctx, wire):
    ctx.echo = EchoCancelManager(pw_cli=str(wire.script))
    body = client.post("/api/audio/echo-cancel", json={"enabled": True, "make_default": True})
    body = body.json()
    assert ctx.settings.virtual_mic_default is True
    d = body["default_mic"]
    assert d["enabled"] and d["active"] and d["previous"] == MIC and not d["pending"]
    assert body["source_name"] == ec.SOURCE_NODE and body["listening_to"] == MIC

    body = client.post(
        "/api/audio/echo-cancel", json={"enabled": True, "make_default": False}
    ).json()
    assert not body["default_mic"]["active"] and wire.default == MIC

    client.post("/api/audio/echo-cancel", json={"enabled": True, "make_default": True})
    body = client.post("/api/audio/echo-cancel", json={"enabled": False}).json()
    assert not body["active"] and wire.default == MIC


def test_virtual_mic_route_for_the_shell(client, ctx, wire):
    ctx.echo = EchoCancelManager(pw_cli=str(wire.script))
    assert "/api/audio/virtual-mic" in auth.LOCAL_PATHS
    assert client.get("/api/audio/virtual-mic").json()["on"] is False
    body = client.post("/api/audio/virtual-mic", json={"on": True}).json()
    assert body == {"supported": True, "on": True, "source_description": None}
    assert ctx.settings.echo_cancel is True
    assert client.post("/api/audio/virtual-mic", json={"on": False}).json()["on"] is False
    assert ctx.settings.echo_cancel is False
