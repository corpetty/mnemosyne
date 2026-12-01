"""Using a paired computer's models (services/peer_compute.py, api/routes/compute.py,
summarization/peer.py, transcription/peer.py): two backends in this process, paired for library
sync, A (a laptop) borrowing B's (a desktop's) LLMs and transcription engine through
`httpx.ASGITransport`. No network, no iroh."""

import asyncio
import os

import httpx
import pytest

from mnemosyne.api.app import create_app
from mnemosyne.config import Settings
from mnemosyne.jobs import JobStatus
from mnemosyne.models.transcript import TranscriptSegment
from mnemosyne.services.sync_peers import SyncPeer, now_iso
from mnemosyne.storage.crypto import MemoryKeyStore
from mnemosyne.summarization.peer import PeerUnavailable
from mnemosyne.summarization.privacy import is_cloud
from mnemosyne.transcription.engine import AudioSource
from mnemosyne.transcription.peer import PeerEngine
from tests.fakes import FakeEngine, FakeProvider

pytestmark = pytest.mark.anyio

ENDPOINTS = {"A": "a" * 64, "B": "b" * 64}
DESKTOP_SEGMENTS = [
    TranscriptSegment(text="Transcribed on the desktop.", speaker="SPEAKER_00", start=0, end=2),
    TranscriptSegment(text="With its big GPU.", speaker="SPEAKER_01", start=2.5, end=4),
]
LAPTOP_SEGMENTS = [TranscriptSegment(text="Done here.", speaker="SPEAKER_00", start=0, end=1)]


class Node:
    def __init__(self, tmp_path, name: str):
        self.name = name
        settings = Settings(
            data_dir=tmp_path / name / "data",
            backup_dir=str(tmp_path / name / "backups"),
            api_token=f"admin-{name}",
        )
        self.app = create_app(settings, keystore=MemoryKeyStore())
        self.ctx = self.app.state.ctx
        self.ctx.sync.sync_interval = None
        self.ctx.sync_peers.set_name(name)

    @property
    def id(self) -> str:
        return self.ctx.sync_peers.self_info().id

    def client(self, token: str | None = None) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {token or self.ctx.settings.api_token}"},
        )


def to_app(app):
    def client_for(peer: SyncPeer) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://peer",
            headers={"Authorization": f"Bearer {peer.token}"},
            timeout=60,
        )

    return client_for


def pair(x: Node, y: Node) -> None:
    _, token_for_x = y.ctx.pairing.add_desktop(x.name, ENDPOINTS[x.name])
    _, token_for_y = x.ctx.pairing.add_desktop(y.name, ENDPOINTS[y.name])
    for me, other, token in ((x, y, token_for_x), (y, x, token_for_y)):
        me.ctx.sync_peers.add(
            SyncPeer(
                id=other.id,
                name=other.name,
                endpoint_id=ENDPOINTS[other.name],
                ticket=f"ticket-{other.name}",
                token=token,
                created_at=now_iso(),
                listen="peer",
            )
        )
        me.ctx.sync.client_for = to_app(other.app)


@pytest.fixture
async def nodes(tmp_path, monkeypatch):
    monkeypatch.setenv("MNEMOSYNE_CONFIG_FILE", str(tmp_path / "config.toml"))
    a, b = Node(tmp_path, "A"), Node(tmp_path, "B")
    pair(a, b)
    # B, the desktop: an LLM server (lent) and a cloud key (never lent), and a fast engine.
    b.ctx.summarizer.providers = {
        "vllm": FakeProvider(models=["Qwen/Qwen3-32B", "small"]),
        "openai": FakeProvider(models=["gpt-x"]),
    }
    b.ctx.settings.default_provider = "vllm"
    b.ctx.models._engine = FakeEngine(segments=DESKTOP_SEGMENTS)
    a.ctx.models._engine = FakeEngine(segments=LAPTOP_SEGMENTS)
    yield a, b
    for n in (a, b):
        await n.ctx.jobs.shutdown()
        n.ctx.repo.close()


def peer_name(node: Node) -> str:
    return f"peer:{node.id}"


# ---- LLMs ----------------------------------------------------------------------------------


async def test_the_desktops_local_models_are_listed_on_the_laptop(nodes):
    a, b = nodes
    async with a.client() as client:
        listed = (await client.get("/api/models")).json()
    peer = next(p for p in listed if p["provider"] == peer_name(b))
    assert peer["label"] == "B (paired computer)"
    assert peer["models"] == ["vllm/Qwen/Qwen3-32B", "vllm/small"]  # never openai/...
    assert not is_cloud(peer_name(b))
    own = next(p for p in listed if p["provider"] == "ollama")
    assert own["label"] == "ollama"


async def test_a_completion_runs_on_the_desktop(nodes):
    a, b = nodes
    desktop = b.ctx.summarizer.providers["vllm"]
    desktop.reply = "From the desktop"
    text = await a.ctx.summarizer.complete(
        "system", "user", peer_name(b), "vllm/Qwen/Qwen3-32B", think=False
    )
    assert text == "From the desktop"
    assert desktop.calls[-1]["model"] == "Qwen/Qwen3-32B"
    assert desktop.calls[-1]["think"] is False


async def test_a_blank_model_uses_the_desktops_default(nodes):
    a, b = nodes
    b.ctx.settings.default_model = "small"
    model = await a.ctx.summarizer.resolve_model(peer_name(b), "")
    assert model == "vllm/small"
    await a.ctx.summarizer.complete("s", "u", peer_name(b), "")
    assert b.ctx.summarizer.providers["vllm"].calls[-1]["model"] == "small"


async def test_a_summary_with_the_desktops_model(nodes):
    a, b = nodes
    b.ctx.summarizer.providers["vllm"].summary = '{"summary": "Planned the launch."}'
    segments = [s.model_dump() for s in DESKTOP_SEGMENTS]
    out = await a.ctx.summarizer.summarize(segments, peer_name(b), "vllm/Qwen/Qwen3-32B")
    assert out["summary"] == "Planned the launch."
    assert out["data"].provider == peer_name(b)


async def test_the_desktop_never_lends_its_cloud_keys(nodes):
    a, b = nodes
    # Not a lent provider in front: the whole name is a model of the desktop's default.
    await a.ctx.summarizer.complete("s", "u", peer_name(b), "openai/gpt-x")
    assert b.ctx.summarizer.providers["vllm"].calls[-1]["model"] == "openai/gpt-x"
    async with a.ctx.sync.client_for(a.ctx.sync_peers.get(b.id)) as as_a:
        body = {"provider": "openai", "model": "gpt-x", "system": "s", "user": "u"}
        r = await as_a.post("/api/compute/complete", json=body)
    assert r.status_code == 400 and "does not lend 'openai'" in r.json()["detail"]
    assert b.ctx.summarizer.providers["openai"].calls == []


async def test_only_a_synced_computer_may_borrow(nodes):
    _, b = nodes
    async with b.client() as admin:  # the admin token is not a synced computer
        assert (await admin.get("/api/compute/models")).status_code == 403
    b.ctx.settings.team_mode = True  # a dedicated team server: nobody's own computer
    async with as_peer(nodes[0], b) as as_a:
        assert (await as_a.get("/api/compute/models")).status_code == 409


def as_peer(x: Node, y: Node) -> httpx.AsyncClient:
    """x calling y's backend with the token y gave it at pairing (a DESKTOP device)."""
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=y.app),
        base_url="http://peer",
        headers={"Authorization": f"Bearer {x.ctx.sync_peers.get(y.id).token}"},
    )


async def test_a_computer_that_hosts_a_team_still_lends_to_its_owner(nodes):
    """Lending is personal like library sync: open on a computer that hosts a team (to its
    owner's paired computers), refused only on a dedicated team server."""
    a, b = nodes
    b.ctx.settings.team_mode, b.ctx.settings.team_owner_id = True, "owner"
    async with as_peer(a, b) as as_a:
        r = await as_a.get("/api/compute/models")
    assert r.status_code == 200, r.text
    assert r.json()["providers"]


async def test_a_computer_in_team_mode_borrows_nothing(nodes):
    """Team meetings never leave the host: no `peer:` provider, no transcription elsewhere."""
    a, b = nodes
    a.ctx.settings.team_mode, a.ctx.settings.team_owner_id = True, "owner"
    a.ctx.settings.transcribe_on = b.id
    assert peer_name(b) not in a.ctx.summarizer.providers
    assert isinstance(await a.ctx.models.job_engine(), FakeEngine)


async def test_an_unreachable_desktop_lists_no_models(nodes):
    a, b = nodes
    a.ctx.sync_peers.update(b.id, listen=None)  # not dialed, and no sidecar running
    assert await a.ctx.summarizer.providers[peer_name(b)].list_models() == []
    with pytest.raises(PeerUnavailable, match="B could not be reached"):
        await a.ctx.summarizer.complete("s", "u", peer_name(b), "vllm/small")


async def test_a_computer_no_longer_paired_has_no_provider(nodes):
    a, b = nodes
    a.ctx.sync_peers.remove(b.id)
    assert peer_name(b) not in a.ctx.summarizer.providers


async def test_borrowed_models_are_never_lent_again(nodes):
    a, b = nodes
    # A's own providers are what it lends: B's peer provider on A is not among them.
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=a.app),
        base_url="http://peer",
        headers={"Authorization": f"Bearer {b.ctx.sync_peers.get(a.id).token}"},
    ) as as_b:
        lent = (await as_b.get("/api/compute/models")).json()["providers"]
    assert all(not p["provider"].startswith("peer:") for p in lent)


async def test_the_budget_follows_the_desktops_model(nodes):
    a, b = nodes
    local = FakeProvider(models=["qwen3-4b"])
    local.max_chars = 20_000
    b.ctx.summarizer.providers = {**b.ctx.summarizer.local_providers, "local": local}
    provider = a.ctx.summarizer.providers[peer_name(b)]
    await provider.list_models()
    chunk = a.ctx.settings.summary_chunk_chars
    assert a.ctx.summarizer.budget(provider, "local/qwen3-4b") == min(20_000, chunk)
    assert a.ctx.summarizer.budget(provider, "vllm/small") == chunk


# ---- transcription -------------------------------------------------------------------------


def audio(tmp_path, name="meeting_mixed.ogg") -> str:
    path = tmp_path / name
    path.write_bytes(b"OggS" + b"\x01" * 4000)
    return str(path)


async def test_the_engine_is_the_desktops_when_chosen(nodes):
    a, b = nodes
    assert isinstance(await a.ctx.models.job_engine(), FakeEngine)  # not chosen: ours
    a.ctx.settings.transcribe_on = b.id
    engine = await a.ctx.models.job_engine()
    assert isinstance(engine, PeerEngine)
    a.ctx.settings.transcribe_on = "gone"  # no longer paired: ours
    assert isinstance(await a.ctx.models.job_engine(), FakeEngine)


async def test_the_desktop_transcribes_and_keeps_no_audio(nodes, tmp_path):
    a, b = nodes
    a.ctx.settings.transcribe_on = b.id
    a.ctx.settings.language = "en"
    engine = await a.ctx.models.job_engine()
    engine.poll_interval = 0.01
    mic, system = audio(tmp_path, "s_mic.ogg"), audio(tmp_path, "s_system.ogg")
    stages = []
    sources = [AudioSource(mic, "mic", "Me"), AudioSource(system, "system")]
    segments = [
        s async for s in engine.transcribe_sources(sources, lambda st, f: stages.append(st))
    ]
    assert [s.text for s in segments] == [s.text for s in DESKTOP_SEGMENTS]
    assert not engine.used_fallback
    assert stages[0] == "Sending the audio to B"
    desktop = b.ctx.models._engine
    sent = desktop.sources[-1]
    assert [(s.kind, s.speaker_label) for s in sent] == [("mic", "Me"), ("system", None)]
    assert all(not os.path.exists(s.path) for s in sent)  # scratch removed
    assert b.ctx.compute_host.tasks == {}  # fetched, then forgotten
    job = next(j for j in b.ctx.jobs.list() if j.kind == "peer_transcribe")
    assert job.status == JobStatus.COMPLETED and job.session_id is None
    assert engine.name.endswith("on B")


async def test_the_voices_come_back_in_their_space(nodes, tmp_path):
    """Voices from different embedders are never compared: the space travels with them."""
    a, b = nodes
    desktop = b.ctx.models._engine
    desktop.last_speaker_embeddings = {"SPEAKER_00": [0.1, 0.2, 0.3]}
    desktop.last_speaker_space = "wespeaker-r34"
    a.ctx.settings.transcribe_on = b.id
    engine = await a.ctx.models.job_engine()
    engine.poll_interval = 0.01
    sources = [AudioSource(audio(tmp_path), "mixed")]
    assert [s async for s in engine.transcribe_sources(sources)]
    assert engine.last_speaker_embeddings == {"SPEAKER_00": [0.1, 0.2, 0.3]}
    assert engine.last_speaker_space == "wespeaker-r34"


async def test_an_unreachable_desktop_falls_back_to_this_computer(nodes, tmp_path):
    a, b = nodes
    a.ctx.settings.transcribe_on = b.id
    a.ctx.sync_peers.update(b.id, listen=None)
    engine = await a.ctx.models.job_engine()
    stages = []
    segments = [
        s
        async for s in engine.transcribe_sources(
            [AudioSource(audio(tmp_path))], lambda st, f: stages.append(st)
        )
    ]
    assert [s.text for s in segments] == ["Done here."]
    assert engine.used_fallback
    assert any(st.endswith("Transcribing on this computer") for st in stages)


async def test_without_fallback_the_job_fails_with_the_reason(nodes, tmp_path):
    a, b = nodes
    a.ctx.settings.transcribe_on = b.id
    a.ctx.settings.transcribe_on_fallback = False
    b.ctx.models._engine.fail = True
    engine = await a.ctx.models.job_engine()
    engine.poll_interval = 0.01
    with pytest.raises(RuntimeError, match="B could not transcribe: fake engine failure"):
        [s async for s in engine.transcribe_sources([AudioSource(audio(tmp_path))])]


async def test_a_meeting_on_the_laptop_is_transcribed_by_the_desktop(nodes, tmp_path):
    a, b = nodes
    a.ctx.settings.transcribe_on = b.id
    async with a.client() as client:
        sid = (await client.post("/api/sessions", json={"name": "Launch"})).json()["id"]
        a.ctx.sessions.set_audio(sid, audio(tmp_path, f"{sid}_mixed.ogg"), [])
        job = (await client.post(f"/api/sessions/{sid}/transcribe")).json()
        done = await a.ctx.jobs.wait(job["id"])
        assert done.status == JobStatus.COMPLETED, done.error
        session = (await client.get(f"/api/sessions/{sid}")).json()
    assert [s["text"] for s in session["transcript"]] == [s.text for s in DESKTOP_SEGMENTS]
    assert a.ctx.models._engine.sources == []  # the laptop's own engine never ran


async def start_task(client: httpx.AsyncClient, path: str, kind: str = "mixed") -> str:
    """The upload as transcription/peer.py does it: the task, then each source's body."""
    r = await client.post("/api/compute/transcribe", json={"sources": [{"kind": kind}]})
    assert r.status_code == 200, r.text
    task_id = r.json()["id"]
    with open(path, "rb") as f:
        r = await client.put(f"/api/compute/transcribe/{task_id}/sources/0", content=f.read())
    assert r.status_code == 200 and r.json() == {"received": 1, "started": True}, r.text
    return task_id


async def test_a_task_belongs_to_the_computer_that_sent_it(nodes, tmp_path):
    a, b = nodes
    async with a.ctx.sync.client_for(a.ctx.sync_peers.get(b.id)) as as_a:
        task_id = await start_task(as_a, audio(tmp_path))
    await b.ctx.jobs.wait(b.ctx.compute_host.tasks[task_id].job_id)
    other = SyncPeer(
        id="c" * 12, name="C", endpoint_id="c" * 64, ticket="t", token="x", created_at=now_iso()
    )
    assert b.ctx.compute_host.get(task_id, other) is None
    assert b.ctx.compute_host.get(task_id, b.ctx.sync_peers.get(a.id)) is not None


async def test_bad_uploads_are_refused(nodes, tmp_path):
    a, b = nodes
    async with a.ctx.sync.client_for(a.ctx.sync_peers.get(b.id)) as as_a:
        odd = {"sources": [{"kind": "video"}]}
        assert (await as_a.post("/api/compute/transcribe", json=odd)).status_code == 400
        many = {"sources": [{"kind": "mic"}] * 9}
        assert (await as_a.post("/api/compute/transcribe", json=many)).status_code == 400
        assert b.ctx.compute_host.tasks == {}
        r = await as_a.post("/api/compute/transcribe", json={"sources": [{"kind": "mic"}]})
        task_id = r.json()["id"]
        url = f"/api/compute/transcribe/{task_id}/sources"
        assert (await as_a.put(f"{url}/1", content=b"x")).status_code == 409  # no such source
        assert (await as_a.put(f"{url}/0", content=b"x")).status_code == 200
        assert (await as_a.put(f"{url}/0", content=b"x")).status_code == 409  # here already


async def test_an_upload_streams_into_the_scratch_folder(nodes, tmp_path):
    """The audio is written as it arrives, into this backend's scratch folder: never spooled
    whole by a form parser into /tmp (tmpfs on some machines)."""
    from mnemosyne.storage.crypto import scratch_dir

    a, b = nodes
    async with a.ctx.sync.client_for(a.ctx.sync_peers.get(b.id)) as as_a:
        r = await as_a.post(
            "/api/compute/transcribe", json={"sources": [{"kind": "mic", "suffix": ".ogg"}]}
        )
        task = b.ctx.compute_host.tasks[r.json()["id"]]
        assert task.folder.parent == scratch_dir()

        async def body():
            for _ in range(3):
                yield b"x" * (700 * 1024)

        r = await as_a.put(f"/api/compute/transcribe/{task.id}/sources/0", content=body())
    assert r.json() == {"received": 1, "started": True}
    await b.ctx.jobs.wait(task.job_id)
    sent = b.ctx.models._engine.sources[-1][0]
    assert sent.path == str(task.folder / "source-0.ogg")
    assert b.ctx.models._engine.transcribed_paths[-1].endswith(".ogg")


async def test_abandoned_and_cancelled_uploads_are_dropped(nodes, tmp_path):
    from mnemosyne.services import peer_compute

    a, b = nodes
    host = b.ctx.compute_host
    peer_a = b.ctx.sync_peers.get(a.id)
    stalled = host.new_task(peer_a, [{"kind": "mic"}], {}, [".ogg"])
    stalled.files[0].write_bytes(b"half")
    # A job cancelled while it waited never ran its own clean-up.
    queued = host.new_task(peer_a, [{"kind": "mic"}], {}, [".ogg"])
    queued.files[0].write_bytes(b"audio")
    queued.received.add(0)
    b.ctx.jobs._limits["peer_transcribe"] = asyncio.Semaphore(0)  # waits for good
    host.start(queued)
    await asyncio.sleep(0)  # the job waits for its turn
    await b.ctx.jobs.cancel(queued.job_id)
    host.prune(now=stalled.touched_at + peer_compute.UPLOAD_IDLE + 1)
    assert stalled.id not in host.tasks and not stalled.folder.exists()
    assert not queued.folder.exists() and queued.finished_at


async def test_a_failed_transcription_there_is_dropped_there(nodes, tmp_path):
    """The fallback runs here: the other computer forgets the task at once."""
    a, b = nodes
    a.ctx.settings.transcribe_on = b.id
    b.ctx.models._engine.fail = True
    engine = await a.ctx.models.job_engine()
    engine.poll_interval = 0.01
    segments = [s async for s in engine.transcribe_sources([AudioSource(audio(tmp_path))])]
    assert [s.text for s in segments] == ["Done here."] and engine.used_fallback
    assert b.ctx.compute_host.tasks == {}


async def test_stopping_during_the_upload_stops_it_there(nodes, tmp_path, monkeypatch):
    a, b = nodes
    a.ctx.settings.transcribe_on = b.id

    async def stopped(self, client, task_id, n, path):
        raise asyncio.CancelledError

    monkeypatch.setattr(PeerEngine, "_send", stopped)
    engine = await a.ctx.models.job_engine()
    with pytest.raises(asyncio.CancelledError):
        [s async for s in engine.transcribe_sources([AudioSource(audio(tmp_path))])]
    assert b.ctx.compute_host.tasks == {}
    assert not any(j.kind == "peer_transcribe" for j in b.ctx.jobs.list())


async def test_a_meeting_for_the_team_is_transcribed_here(nodes):
    """A meeting waiting to move to the team this computer is in: its audio goes to the
    team's computer only, never to this person's other computer."""
    from mnemosyne.services.team_move import PendingMove

    a, b = nodes
    a.ctx.settings.transcribe_on = b.id
    a.ctx.team_moves.store.pending["m1"] = PendingMove(session_id="m1", added_at=now_iso())
    assert isinstance(await a.ctx.models.job_engine(session_id="m1"), FakeEngine)
    assert isinstance(await a.ctx.models.job_engine(session_id="m2"), PeerEngine)


async def test_an_english_only_transcriber_refuses_before_the_audio_is_sent(
    nodes, tmp_path, monkeypatch
):
    """B's transcriber is Phonon-2 (English only): a meeting in another language, or one
    left to auto-detect, is refused up front and transcribed here."""
    from mnemosyne.transcription import registry

    a, b = nodes
    monkeypatch.setattr(registry, "resolve_transcriber", lambda settings, kind=None: "phonon")
    a.ctx.settings.transcribe_on = b.id
    for language in ("de", ""):
        a.ctx.settings.language = language
        engine = await a.ctx.models.job_engine()
        stages = []
        segments = [
            s
            async for s in engine.transcribe_sources(
                [AudioSource(audio(tmp_path))], lambda st, f, stages=stages: stages.append(st)
            )
        ]
        assert [s.text for s in segments] == ["Done here."] and engine.used_fallback
        assert any("Phonon-2, does English only" in st for st in stages)
    assert b.ctx.models._engine.sources == [] and b.ctx.compute_host.tasks == {}


async def test_a_summary_reads_the_desktops_limits_first(nodes):
    """Nothing listed the desktop's models since this backend started: the summary still
    splits for its built-in model's small context."""
    a, b = nodes
    local = FakeProvider(models=["qwen3-4b"], summary='{"summary": "Part."}')
    local.max_chars = 300
    b.ctx.summarizer.providers = {**b.ctx.summarizer.local_providers, "local": local}
    segments = [
        {"text": f"Line {n} of a long meeting.", "speaker": "S", "start": n, "end": n + 1}
        for n in range(40)
    ]
    await a.ctx.summarizer.summarize(segments, peer_name(b), "local/qwen3-4b")
    assert len(local.calls) > 2  # parts, then the merge


async def test_without_the_desktops_limits_its_built_in_model_is_assumed(nodes):
    from mnemosyne.summarization.local import LocalProvider

    a, b = nodes
    a.ctx.sync_peers.update(b.id, listen=None)
    provider = a.ctx.summarizer.providers[peer_name(b)]
    await provider.prepare()
    assert provider.max_chars_for("local/qwen3-4b") == LocalProvider.max_chars
    assert provider.max_chars_for("vllm/small") == 0
