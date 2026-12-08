"""PipeWire echo cancellation without touching the user's PipeWire config.

`libpipewire-module-echo-cancel` (WebRTC AEC) is loaded into a long-lived
`pw-cli` child in *monitor mode*: the default output's monitor is the
reference signal, so nothing has to be rerouted. It exposes a virtual source
("Mnemosyne: mic (echo cancelled)") that users pick as their microphone. The
module lives exactly as long as the child process; stopping it (or the
backend exiting) removes the source again.

With noise suppression (audio/noise_suppression.py) a second child loads DeepFilterNet behind
the canceller: the canceller's source is then the internal "mnemosyne_aec_raw" (what our
recordings read) and the visible source, still "mnemosyne_aec_source", comes out of the noise
suppressor. DeepFilterNet aborts its process when it falls behind; being its own child, that
leaves the canceller and any recording of it alone, and a plain copy takes the visible source over.

On a Mac there is no PipeWire: echo cancellation is Apple's voice processing on the microphone
being recorded (the capture sidecar's `--voice-processing`, audio/coreaudio.py). "Running" then
only means the next recordings of a microphone go through it; there is no process, no separate
source, no microphone to pick and no noise suppressor behind it (voice processing turns noise
down by itself).

"Make it the default microphone" (`virtual_mic_default`): while the visible source runs it is
PipeWire's default source (`wpctl set-default`), so apps that just use "the default mic" get it;
the default from before comes back when it stops or the backend exits. The canceller must then
never follow the default (it would feed on itself): without a chosen mic, its capture side is
pinned to the default source from before we took it over.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .noise_suppression import RAW_SOURCE_NODE, Denoise, filter_chain_command

logger = logging.getLogger(__name__)

SOURCE_NODE = "mnemosyne_aec_source"
CAPTURE_NODE = "mnemosyne_aec_capture"
SOURCE_DESCRIPTION = "Mnemosyne: mic (echo cancelled)"

MODULE_PATHS = (
    "/usr/lib64/pipewire-0.3/libpipewire-module-echo-cancel.so",
    "/usr/lib/pipewire-0.3/libpipewire-module-echo-cancel.so",
    "/usr/lib/x86_64-linux-gnu/pipewire-0.3/libpipewire-module-echo-cancel.so",
    "/usr/lib/aarch64-linux-gnu/pipewire-0.3/libpipewire-module-echo-cancel.so",
)


# PipeWire node names are plain identifiers; anything else is not put into the module args.
_NODE_NAME = re.compile(r"^[A-Za-z0-9_.:@+-]+$")


def valid_mic(mic: str | None) -> str | None:
    """The mic node name to capture from, or None for the default source. Never our own
    echo-cancelled source (it would feed on itself), never a malformed name."""
    if not mic:
        return None
    if mic.startswith("mnemosyne_aec") or not _NODE_NAME.match(mic):
        raise ValueError(f"Cannot use {mic!r} as the echo canceller's microphone")
    return mic


def load_command(
    source_name: str = SOURCE_NODE,
    description: str = SOURCE_DESCRIPTION,
    mic: str | None = None,
    capture_name: str = CAPTURE_NODE,
    denoise: Denoise | None = None,
) -> str:
    """pw-cli command loading the module. With `mic` (a node.name) the capture side is pinned
    to that microphone and never moved; without it WirePlumber picks the default source.
    With `denoise` the canceller works in mono without WebRTC's own (milder) noise suppression
    and its source is the internal one the noise suppressor's chain (`chain_command`) reads."""
    mic = valid_mic(mic)
    target = f' target.object = "{mic}" node.dont-reconnect = true' if mic else ""
    extra = ""
    if denoise is not None:
        source_name, description = RAW_SOURCE_NODE, "Mnemosyne: echo canceller (internal)"
        extra = (
            "audio.channels = 1 audio.position = [ MONO ] "
            "aec.args = { webrtc.noise_suppression = false } "
        )
    return (
        f"load-module libpipewire-module-echo-cancel {{ monitor.mode = true {extra}"
        f'capture.props = {{ node.name = "{capture_name}" '
        f'node.description = "Mnemosyne AEC capture"{target} }} '
        f'source.props = {{ node.name = "{source_name}" node.description = "{description}" }} '
        "}\n"
    )


def chain_command(denoise: Denoise | None) -> str:
    """pw-cli command for the visible source behind the canceller's internal one: DeepFilterNet,
    or with None a plain copy (after the noise suppressor crashed)."""
    return filter_chain_command(denoise, RAW_SOURCE_NODE, SOURCE_NODE)


def default_source_name() -> str | None:
    """node.name of PipeWire's default source right now (WirePlumber's choice), or None."""
    if shutil.which("wpctl") is None:
        return None
    try:
        result = subprocess.run(
            ["wpctl", "inspect", "@DEFAULT_AUDIO_SOURCE@"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        logger.debug("wpctl inspect failed", exc_info=True)
        return None
    if result.returncode != 0:
        return None
    match = re.search(r'\bnode\.name = "([^"]+)"', result.stdout)
    return match.group(1) if match else None


def set_default_source(node_id: int) -> bool:
    """Make a node PipeWire's default source (WirePlumber remembers it by name)."""
    if shutil.which("wpctl") is None:
        return False
    try:
        result = subprocess.run(
            ["wpctl", "set-default", str(int(node_id))],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        logger.warning("wpctl set-default failed", exc_info=True)
        return False
    if result.returncode != 0:
        logger.warning("wpctl set-default %s: %s", node_id, result.stderr.strip())
    return result.returncode == 0


def _ours(node_name: str | None) -> bool:
    return bool(node_name) and node_name.startswith("mnemosyne_aec")


@dataclass
class EchoCancelStatus:
    supported: bool
    reason: str | None
    active: bool
    source_node_id: int | None
    mic: str | None = None  # node.name the running module captures from (None: default source)
    denoise: Denoise | None = None  # the noise suppressor it runs with, if any
    # Noise suppression was asked for and did not start (the canceller runs without it).
    denoise_error: str | None = None
    # node.name the canceller hears: the chosen mic, the pinned default, or the default now.
    listening_to: str | None = None
    # The visible source is PipeWire's default source (virtual_mic_default).
    is_default: bool = False
    # The default from before, given back when the source stops.
    previous_default: str | None = None
    # It was asked to be the default and could not be.
    default_error: str | None = None


class EchoCancelManager:
    # On a Mac: recordings of a microphone go through voice processing.
    _mac_on = False

    def __init__(self, pw_cli: str = "pw-cli"):
        self.pw_cli = pw_cli
        self._proc: asyncio.subprocess.Process | None = None  # the canceller
        # The noise suppressor's chain (or the plain copy standing in for it), its own child.
        self._chain: asyncio.subprocess.Process | None = None
        self.mic: str | None = None  # what the running module captures from
        # The noise suppressor asked for behind it; denoise_error when it did not start.
        self.denoise: Denoise | None = None
        self.denoise_error: str | None = None
        # The running canceller's source is the internal one behind the chain (what recordings
        # read, so a crashed noise suppressor never touches them).
        self.raw_source = False
        self._watch_task: asyncio.Task | None = None
        # What the running module's capture side is pinned to: `mic`, or with make_default and
        # no mic the default source from before (None: it follows the default source).
        self.capture_mic: str | None = None
        # virtual_mic_default as the running source was started with it.
        self.make_default = False
        self.is_default = False
        self.previous_default: str | None = None  # to give back when it stops
        self.default_error: str | None = None

    # ---- capability ----------------------------------------------------

    def supported(self) -> tuple[bool, str | None]:
        if sys.platform == "darwin":
            from . import coreaudio

            return coreaudio.voice_processing_supported()
        if shutil.which(self.pw_cli) is None:
            return False, "pw-cli not found (PipeWire tools not installed)"
        if not any(Path(p).is_file() for p in MODULE_PATHS):
            return (
                False,
                "libpipewire-module-echo-cancel.so not installed (pipewire-module-* package)",
            )
        return True, None

    # ---- lifecycle -----------------------------------------------------

    @property
    def active(self) -> bool:
        if sys.platform == "darwin":
            return self._mac_on
        return self._proc is not None and self._proc.returncode is None

    async def start(
        self, mic: str | None = None, denoise: Denoise | None = None, make_default: bool = False
    ) -> EchoCancelStatus:
        """Load the module capturing from `mic` (a node.name; None = the default source), with
        DeepFilterNet behind it when `denoise` is given. Already running otherwise: restart it.
        When the noise suppressor does not come up, a plain copy of the canceller's audio is
        the visible source instead.

        With `make_default` the visible source becomes PipeWire's default source while it runs
        (the default from before comes back at stop()). Turning only that on or off changes the
        default without a restart when the capture side is already pinned.

        On a Mac: microphones are recorded through voice processing from the next recording on
        (`mic`, `denoise` and `make_default` do not apply)."""
        if sys.platform == "darwin":
            return self._start_mac()
        mic = valid_mic(mic)
        ok, reason = self.supported()
        if not ok:
            return EchoCancelStatus(False, reason, False, None)
        if self.active:
            if mic == self.mic and denoise == self.denoise:
                if make_default == self.make_default:
                    return await self.status()
                if not make_default:
                    self.make_default = False
                    await self._release_default()
                    return await self.status()
                if self.capture_mic is not None:  # pinned already: no restart needed
                    self.make_default = True
                    await self._claim_default(None)
                    return await self.status()
            await self.stop()
        self.mic, self.denoise, self.denoise_error = mic, denoise, None
        self.make_default, self.default_error, self.previous_default = make_default, None, None
        pin = mic
        if make_default:
            # Read before our source exists: a default left on ours by a crash is not one.
            now = await asyncio.to_thread(default_source_name)
            self.previous_default = None if _ours(now) else now
            if pin is None:
                try:
                    pin = valid_mic(self.previous_default)
                except ValueError:
                    pin = None
        st = await self._start_linux(pin, denoise)
        if st.active and make_default:
            await self._claim_default(st.source_node_id)
            return await self.status()
        return st

    async def _start_linux(self, pin: str | None, denoise: Denoise | None) -> EchoCancelStatus:
        mic = self.mic
        if denoise is None:
            return await self._load(pin)
        st = await self._load(pin, denoise)
        if not st.active:  # the mono canceller did not come up: try it as it always ran
            logger.warning("Echo cancellation for noise suppression did not start; plain")
            self.denoise_error = "The noise suppressor did not start"
            st = await self._load(pin)
            st.denoise_error = self.denoise_error if st.active else None
            return st
        node = await self._load_chain(denoise)
        if node is None:
            logger.warning("Noise suppression did not start; echo cancellation without it")
            self.denoise_error = "The noise suppressor did not start"
            node = await self._load_chain(None)
            if node is None:
                await self.stop()
                return EchoCancelStatus(True, "module loaded but no source appeared", False, None)
            return EchoCancelStatus(True, None, True, node, mic, None, self.denoise_error)
        assert self._chain is not None
        self._watch_task = asyncio.create_task(self._watch(self._chain))
        return EchoCancelStatus(True, None, True, node, mic, denoise)

    # ---- the default microphone ----------------------------------------------

    async def _claim_default(self, node: int | None) -> None:
        """Make the visible source the default source, remembering the one before."""
        if self.capture_mic is None:
            # Following the default, the canceller would hear itself.
            self.default_error = "Could not tell which microphone is the default now"
            logger.warning("Not making the echo-cancelled mic the default: %s", self.default_error)
            return
        if node is None:
            node = await asyncio.to_thread(find_source_node)
        if node is None:
            return
        if self.previous_default is None:
            now = await asyncio.to_thread(default_source_name)
            self.previous_default = None if _ours(now) else now
        if await asyncio.to_thread(set_default_source, node):
            self.is_default, self.default_error = True, None
            logger.info(
                "The echo-cancelled mic is the default source (was %s)", self.previous_default
            )
        else:
            self.is_default = False
            self.default_error = "wpctl could not change the default microphone"
            if shutil.which("wpctl") is None:
                self.default_error = "wpctl not found (WirePlumber tools not installed)"

    async def _release_default(self) -> None:
        """Give the default source back to the one from before (if it is still there)."""
        was, previous = self.is_default, self.previous_default
        self.is_default, self.previous_default, self.default_error = False, None, None
        if not was or previous is None:
            return
        node = await asyncio.to_thread(find_source_node, previous)
        if node is None:
            logger.info(
                "The default source from before (%s) is gone; WirePlumber picks one", previous
            )
            return
        if await asyncio.to_thread(set_default_source, node):
            logger.info("Default source given back to %s", previous)

    def _start_mac(self) -> EchoCancelStatus:
        from . import coreaudio

        ok, reason = self.supported()
        if not ok:
            self._set_mac(False)
            return EchoCancelStatus(False, reason, False, None)
        logger.info("Echo cancellation: microphones are recorded through voice processing")
        self._set_mac(True)
        self.mic, self.denoise, self.denoise_error = None, None, None
        return EchoCancelStatus(True, None, coreaudio.voice_processing(), None)

    def _set_mac(self, on: bool) -> None:
        from . import coreaudio

        self._mac_on = on
        coreaudio.set_voice_processing(on)

    async def _watch(self, chain: asyncio.subprocess.Process) -> None:
        """DeepFilterNet aborts the process it runs in once it falls a second behind (a computer
        too busy for it). The canceller, in its own process, keeps running, and so does any
        recording of it; a plain copy brings the visible source back, and the status says so."""
        await chain.wait()
        if chain is not self._chain or not self.active:  # stopped or restarted on purpose
            return
        logger.warning(
            "The noise suppressor's pw-cli exited (%s); echo cancellation without it",
            chain.returncode,
        )
        self._chain = None
        # What was asked stays in self.denoise: not retried until it changes.
        self.denoise_error = "The noise suppressor stopped (the computer was too busy for it)"
        node = await self._load_chain(None)
        if node is None:
            logger.warning("The plain copy behind the echo canceller did not start either")
        elif self.is_default:  # a new node of the same name: make sure it is the default again
            await asyncio.to_thread(set_default_source, node)

    async def _spawn(self, command: str) -> asyncio.subprocess.Process:
        proc = await asyncio.create_subprocess_exec(
            self.pw_cli,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        assert proc.stdin is not None
        proc.stdin.write(command.encode())
        await proc.stdin.drain()
        return proc

    async def _appears(self, node_name: str) -> int | None:
        """Give PipeWire a moment to create the node, then verify."""
        for _ in range(20):
            await asyncio.sleep(0.1)
            node = await asyncio.to_thread(find_source_node, node_name)
            if node is not None:
                return node
        return None

    async def _load(self, mic: str | None, denoise: Denoise | None = None) -> EchoCancelStatus:
        """The canceller; with `denoise` in mono with the internal source, chain not loaded yet."""
        logger.info(
            "Loading PipeWire echo-cancel module (monitor mode, mic %s%s)",
            mic or "default source",
            f", DeepFilterNet {denoise.limit_db} dB behind it" if denoise else "",
        )
        self._proc = await self._spawn(load_command(mic=mic, denoise=denoise))
        self.capture_mic, self.raw_source = mic, denoise is not None
        node = await self._appears(RAW_SOURCE_NODE if denoise else SOURCE_NODE)
        if node is not None:
            return EchoCancelStatus(True, None, True, node, self.mic, denoise)
        await self.stop()
        return EchoCancelStatus(True, "module loaded but no source appeared", False, None)

    async def _load_chain(self, denoise: Denoise | None) -> int | None:
        """The visible source behind the canceller: DeepFilterNet, or with None a plain copy.
        Its node id, or None (and nothing left running) when it did not appear."""
        self._chain = await self._spawn(chain_command(denoise))
        node = await self._appears(SOURCE_NODE)
        if node is None:
            await self._end(self._chain)
            self._chain = None
        return node

    async def stop(self) -> None:
        if sys.platform == "darwin" or self._mac_on:
            self._set_mac(False)
        # The default first, so apps move to the real mic before our source goes away.
        await self._release_default()
        self.make_default = False
        chain, self._chain = self._chain, None
        proc, self._proc = self._proc, None
        if chain is not None:
            await self._end(chain)
        if proc is not None and proc.returncode is None:
            logger.info("Unloading PipeWire echo-cancel module")
            await self._end(proc)

    @staticmethod
    async def _end(proc: asyncio.subprocess.Process) -> None:
        if proc.returncode is not None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
            proc.terminate()
            await asyncio.wait_for(proc.wait(), timeout=3.0)
        except (TimeoutError, ProcessLookupError):
            proc.kill()
            await proc.wait()

    async def status(self) -> EchoCancelStatus:
        ok, reason = self.supported()
        if sys.platform == "darwin":
            return EchoCancelStatus(ok, reason, ok and self._mac_on, None)
        node = await asyncio.to_thread(find_source_node) if ok else None
        active = self.active and node is not None
        listening = None
        if active:
            listening = self.capture_mic
            if listening is None:
                now = await asyncio.to_thread(default_source_name)
                listening = None if _ours(now) else now
        return EchoCancelStatus(
            ok,
            reason,
            active,
            node,
            self.mic if active else None,
            self.denoise if active and not self.denoise_error else None,
            self.denoise_error if active else None,
            listening,
            active and self.is_default,
            self.previous_default if active else None,
            self.default_error if active else None,
        )


def find_source_node(node_name: str = SOURCE_NODE) -> int | None:
    """Return the PipeWire node id of the echo-cancelled source, if present."""
    try:
        result = subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=5)
        if result.returncode != 0:
            return None
        for obj in json.loads(result.stdout):
            if obj.get("type") != "PipeWire:Interface:Node":
                continue
            props = obj.get("info", {}).get("props", {})
            if props.get("node.name") == node_name:
                return obj["id"]
    except Exception:
        logger.debug("pw-dump failed", exc_info=True)
    return None
