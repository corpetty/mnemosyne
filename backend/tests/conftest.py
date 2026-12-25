"""Shared fixtures. Every test gets a fresh app with its own temp data dir and
config file, a FakeEngine in place of WhisperX, and no real LLM providers."""

import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mnemosyne.api.app import create_app
from mnemosyne.api.routes import audio as audio_routes
from mnemosyne.audio.capture import AudioDevice, RecordingProcess, RecordingSession
from mnemosyne.config import Settings
from tests.fakes import FakeEngine, FakeProvider, FakeTranscriber

# config.py loads backend/.env on import. Scrub every settings field from the
# environment so a developer's keys, vault, or model choices never leak into tests.
for _name in Settings.model_fields:
    os.environ.pop(_name.upper(), None)
for _key in (
    "MNEMOSYNE_DATA_DIR",
    "MNEMOSYNE_CONFIG_FILE",
    "MNEMOSYNE_APP_PID",
    "MNEMOSYNE_LANGUAGE",
):
    os.environ.pop(_key, None)


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "linux_only(reason): needs PipeWire, /proc, systemd or libc; skipped elsewhere"
    )


def pytest_collection_modifyitems(config, items):
    if sys.platform == "linux":
        return
    for item in items:
        marker = item.get_closest_marker("linux_only")
        if marker:
            reason = marker.args[0] if marker.args else marker.kwargs.get("reason", "")
            item.add_marker(pytest.mark.skip(reason=f"Linux only: {reason}"))


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def settings(tmp_path, monkeypatch) -> Settings:
    monkeypatch.setenv("MNEMOSYNE_CONFIG_FILE", str(tmp_path / "config.toml"))
    # Model downloads are watched in this cache (services/model_downloads.py): not the real one.
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hf"))
    # backup_dir: never the real ~/Documents/Mnemosyne backups
    # use_our_servers off: no test publishes to, mirrors on or dials Mnemosyne's real servers
    # (services/ours.py); the tests of that opt in, and `no_our_servers` refuses the name anyway.
    return Settings(
        data_dir=tmp_path / "data",
        backup_dir=str(tmp_path / "backups"),
        use_our_servers=False,
    )


@pytest.fixture(autouse=True)
def config_file(tmp_path, monkeypatch):
    """Settings saved by the code under test (a generated API token, remote access turned on by
    services/pairing_prep.py) never reach the real config file, whichever way the app is built."""
    monkeypatch.setenv("MNEMOSYNE_CONFIG_FILE", str(tmp_path / "config.toml"))


@pytest.fixture
def keystore():
    """Tests never touch the real keyring."""
    from mnemosyne.storage.crypto import MemoryKeyStore

    return MemoryKeyStore()


@pytest.fixture
def app(settings, keystore):
    app = create_app(settings, keystore=keystore)
    # The live-publication watcher never runs on its own in a test (it would publish followed
    # links behind the test's back); tests/test_live_publications.py ticks it.
    app.state.ctx.live_watcher.interval = 0
    # Nor do publication bridges (rooms, one-shot VERSIONs): tests/test_live_publications.py
    # turns them on where it drives a room.
    app.state.ctx.live_bridges.enabled = False
    # Nor does the record sealer (it would seal behind a test's seal counts);
    # tests/test_record_sealer.py ticks it.
    app.state.ctx.record_sealer.interval = 0
    return app


@pytest.fixture
def ctx(app):
    return app.state.ctx


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
def no_sleep_inhibitor(monkeypatch):
    """Never hold a real sleep inhibitor on the machine running the tests (services/awake.py)."""
    from mnemosyne.services import awake

    def spawn(reason):
        raise OSError("no systemd-inhibit in tests")

    monkeypatch.setattr(awake, "_spawn", spawn)


@pytest.fixture(autouse=True)
def no_tailscale(monkeypatch):
    """Never ask the machine's own Tailscale (services/team_host.py); tests stand one in."""
    from mnemosyne.services import team_host

    monkeypatch.setattr(team_host, "tailscale_name", lambda: "")


@pytest.fixture(autouse=True)
def no_tunnel(monkeypatch):
    """Never open a public tunnel (Tailscale Funnel, or a downloaded cloudflared) from a test:
    none can be opened by default; tests stand a fake one in (services/tunnel.py). The tunnel's
    own tests call the real function they imported."""
    from mnemosyne.services import tunnel

    async def refuse(app, port):
        raise tunnel.TunnelError("no tunnel in tests")

    monkeypatch.setattr(tunnel, "open_tunnel", refuse)


@pytest.fixture(autouse=True)
def no_our_servers(monkeypatch):
    """Never reach Mnemosyne's real relay or host (petty.services) from a test: the name does
    not resolve. Tests of the defaults (services/ours.py) use a fake transport."""
    import socket

    real = socket.getaddrinfo

    def getaddrinfo(host, *args, **kwargs):
        if isinstance(host, str) and host.rstrip(".").lower().endswith("petty.services"):
            raise socket.gaierror(socket.EAI_NONAME, "petty.services is not reachable in tests")
        return real(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


@pytest.fixture(autouse=True)
def no_link_sidecar(monkeypatch, tmp_path):
    """Exports never run a real mnemosyne-link (a dev build in link/target, or one on PATH):
    none by default, tests stand one in with MNEMOSYNE_LINK_BIN (services/vault_sync.py)."""
    monkeypatch.setenv("MNEMOSYNE_LINK_BIN", str(tmp_path / "no-mnemosyne-link"))


@pytest.fixture(autouse=True)
def no_silero(monkeypatch):
    """Never fetch or load the Silero VAD (transcription/speech_gate.py): unavailable by
    default, which keeps every mic line. Tests of the gate patch `speech_frames`."""
    from mnemosyne.transcription import speech_gate

    def boom():
        raise OSError("no Silero in tests")

    monkeypatch.setattr(speech_gate, "_open_session", boom)
    monkeypatch.setattr(speech_gate, "_session", None)
    monkeypatch.setattr(speech_gate, "_failed_at", None)
    monkeypatch.setattr(speech_gate, "_logged", False)


@pytest.fixture(autouse=True)
def fake_embedder(monkeypatch):
    """Never download an embedding model: hashed embeddings with a few synonyms."""
    from mnemosyne.search import embeddings

    monkeypatch.setattr(
        embeddings,
        "build_embedder",
        lambda settings: embeddings.HashEmbedder(
            synonyms=[{"budget", "costs", "spending"}, {"ship", "launch", "release"}]
        ),
    )


@pytest.fixture(autouse=True)
def fake_live_transcriber(monkeypatch) -> FakeTranscriber:
    """Never build a real (model-downloading) live transcriber in tests."""
    from mnemosyne.services.model_service import ModelService

    fake = FakeTranscriber()
    monkeypatch.setattr(ModelService, "live_transcriber", property(lambda self: fake))
    # ...nor a real speaker embedder (it would download and load pyannote)...
    monkeypatch.setattr(ModelService, "live_embedder", property(lambda self: None))
    # ...nor the live re-diarizer (it would load Nemotron onto the GPU).
    monkeypatch.setattr(ModelService, "live_rediarizer", property(lambda self: None))
    # ...nor Nemotron streaming (same reason).
    monkeypatch.setattr(ModelService, "live_stream_model", property(lambda self: None))
    return fake


@pytest.fixture
def fake_engine(ctx) -> FakeEngine:
    engine = FakeEngine()
    ctx.models._engine = engine
    return engine


@pytest.fixture
def fake_provider(ctx) -> FakeProvider:
    provider = FakeProvider()
    ctx.summarizer.providers = {"fake": provider}
    return provider


def drain_until_job(ws, job_id: str) -> list[dict]:
    """Read WS events until the given job reaches a terminal state."""
    events = []
    while True:
        msg = ws.receive_json()
        events.append(msg)
        if msg["type"] == "job" and msg["job"]["id"] == job_id:
            if msg["job"]["status"] in ("completed", "failed", "cancelled"):
                return events


def stop_and_finish(client, session_id: str, body: dict | None = None) -> tuple[dict, dict]:
    """Stop a recording and wait for its `finish` job (encode, mix, maybe queue transcription).
    Returns (the stop response, the finished job record)."""
    with client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "hello"
        stopped = client.post(f"/api/audio/stop/{session_id}", json=body or {}).json()
        drain_until_job(ws, stopped["job_id"])
    return stopped, client.get(f"/api/jobs/{stopped['job_id']}").json()


def run_summarize(client, session_id: str, body: dict | None = None) -> dict:
    """POST /summarize and wait for the job; return the final job record."""
    with client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "hello"
        resp = client.post(f"/api/sessions/{session_id}/summarize", json=body or {})
        assert resp.status_code == 200, resp.text
        job = resp.json()
        assert job["kind"] == "summarize"
        drain_until_job(ws, job["id"])
    return client.get(f"/api/jobs/{job['id']}").json()


@pytest.fixture
def transcribed_session(client, ctx, fake_engine) -> dict:
    """A session whose transcript was produced by the FakeEngine via the job runner."""
    sid = client.post("/api/sessions", json={"name": "Transcribed"}).json()["id"]
    ctx.sessions.set_audio(sid, "/fake/mixed.ogg", [])
    with client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "hello"
        job = client.post(f"/api/sessions/{sid}/transcribe").json()
        drain_until_job(ws, job["id"])
    return client.get(f"/api/sessions/{sid}").json()


class _FakeProc:
    """A recorder that runs until it is stopped, like pw-record."""

    def __init__(self):
        self.returncode = None

    def terminate(self):
        self.returncode = 0

    def kill(self):
        self.returncode = -9

    async def wait(self):
        return self.returncode


@pytest.fixture
def fake_pipewire(monkeypatch, tmp_path):
    devices = [
        AudioDevice(id=1, name="mic", description="Built-in Mic", media_class="Audio/Source"),
        AudioDevice(id=2, name="spk", description="Speakers", media_class="Audio/Sink"),
    ]

    async def start_recording(device_ids, output_dir, **_):
        output_dir.mkdir(parents=True, exist_ok=True)
        session = RecordingSession(session_id="rec00001", output_dir=output_dir)
        for d in device_ids:
            session.processes.append(
                RecordingProcess(
                    device_id=d, process=_FakeProc(), output_path=output_dir / f"dev{d}.wav"
                )
            )
        session.is_recording = True
        return session

    async def stop_recording(session):
        session.is_recording = False
        files = []
        for p in session.processes:
            path = p.output_path.with_suffix(".ogg")
            path.write_bytes(b"ogg")
            files.append(path)
        return files

    def mix_audio_files(inputs, output):
        output = Path(output).with_suffix(".ogg")
        output.write_bytes(b"mixed")
        return output

    monkeypatch.setattr(audio_routes, "list_devices", lambda: devices)
    monkeypatch.setattr(audio_routes, "start_recording", start_recording)
    monkeypatch.setattr(audio_routes, "stop_recording", stop_recording)
    monkeypatch.setattr(audio_routes, "mix_audio_files", mix_audio_files)
    return devices
