"""Meetings from media links (services/media_link.py). Nothing here reaches the network: the
download and yt-dlp are replaced by fakes."""

import shutil
from pathlib import Path

import pytest

from mnemosyne.config import MeetingType
from mnemosyne.models.session import ExternalNotes
from mnemosyne.services import media_link, media_tool
from mnemosyne.services.external_notes import notes_hint
from mnemosyne.services.media_link import LinkError
from tests.conftest import drain_until_job

YT = {
    "title": "How we ship: a podcast about releases",
    "channel": "Builders",
    "uploader": "builders",
    "description": "Ana and Ben talk about release trains.",
    "duration": 1830,
    "upload_date": "20261201",
    "extractor_key": "Youtube",
    "webpage_url": "https://www.youtube.com/watch?v=abc",
    "chapters": [{"start_time": 0, "title": "Intro"}, {"start_time": 90, "title": "Trains"}],
}


# ---- the link ---------------------------------------------------------------------


def test_links_are_checked():
    assert media_link.check_url(" https://x.org/a ") == "https://x.org/a"
    for bad in ("ftp://x.org/a.mp3", "file:///etc/passwd", "x.org", ""):
        with pytest.raises(LinkError):
            media_link.check_url(bad)
    with pytest.raises(LinkError, match="feed"):
        media_link.check_url("https://x.org/show/feed.rss")
    assert media_link.is_direct("https://cdn.x.org/ep12.MP3?token=1")
    assert not media_link.is_direct("https://www.youtube.com/watch?v=abc")


def test_private_addresses_are_not_public():
    assert not media_link.public_host("127.0.0.1")
    assert not media_link.public_host("10.1.2.3")
    assert not media_link.public_host("::1")


def test_ytdlp_info_becomes_the_page_details():
    info = media_link.from_ytdlp("https://youtu.be/abc", YT)
    assert info.title == "How we ship: a podcast about releases"
    assert info.channel == "Builders"
    assert info.upload_date == "2026-12-01"
    assert info.url == "https://www.youtube.com/watch?v=abc"
    text = media_link.describe(info)
    assert "Channel / show: Builders" in text
    assert "- 1:30 Trains" in text
    assert "Length: 30:30" in text
    assert "release trains" in text


def test_playlists_and_live_streams_are_refused():
    with pytest.raises(LinkError, match="playlist"):
        media_link.from_ytdlp("u", {"_type": "playlist", "entries": []})
    with pytest.raises(LinkError, match="live"):
        media_link.from_ytdlp("u", {"title": "x", "is_live": True})


def test_the_summary_reads_the_page_as_the_page_not_as_an_assistants_notes():
    page = ExternalNotes(source="Link", text="Title: Ep 1", filename="https://x.org")
    hint = notes_hint([page])
    assert "published media" in hint and "Title: Ep 1" in hint
    assert "Another assistant" not in hint
    both = notes_hint([page, ExternalNotes(source="Zoom", text="Zoom recap")])
    assert "Another assistant" in both and "Title: Ep 1" in both


def test_the_tool_is_stale_after_a_few_days(settings, tmp_path):
    d = tmp_path / "data"
    assert media_tool.stale(d)
    media_tool.program(d).parent.mkdir(parents=True)
    media_tool.program(d).write_text("#!/bin/sh\n")
    (media_tool.home(d) / "installed.json").write_text('{"version": "1", "updated_at": 1000}')
    assert media_tool.installed(d) and media_tool.version(d) == "1"
    assert not media_tool.stale(d, now=1000 + 60)
    assert media_tool.stale(d, now=1000 + media_tool.UPDATE_AFTER + 1)


# ---- the import job ---------------------------------------------------------------


@pytest.fixture
def fake_fetch(monkeypatch, tmp_path):
    """Downloads write a small file; mixing copies it; yt-dlp answers with YT."""
    calls = {"probe": 0, "ensure": [], "fail_probe": 0}

    def write(folder: Path, name: str) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        out = folder / name
        out.write_bytes(b"RIFF fake audio")
        return out

    async def download_direct(url, folder, progress, restricted=False):
        progress(0.5)
        return write(folder, "link_ep12.mp3")

    async def download_tool(app, info, folder, progress, restricted=False):
        calls["restricted"] = restricted
        progress(1.0)
        return write(folder, "link_media.webm")

    async def probe(app, url, restricted=False):
        calls["probe"] += 1
        if calls["fail_probe"]:
            calls["fail_probe"] -= 1
            raise LinkError("Sign in to confirm you are not a bot")
        return media_link.from_ytdlp(url, YT)

    async def ensure(data_dir, report, *, update=False):
        calls["ensure"].append(update)
        return update

    def mix(inputs, output):
        out = Path(output)
        shutil.copy(inputs[0], out)
        return out

    monkeypatch.setattr(media_link, "download_direct", download_direct)
    monkeypatch.setattr(media_link, "download_tool", download_tool)
    monkeypatch.setattr(media_link, "probe", probe)
    monkeypatch.setattr(media_link, "file_tags", lambda p: {"title": "Episode 12", "album": "Show"})
    monkeypatch.setattr(media_tool, "ensure", ensure)
    monkeypatch.setattr(media_tool, "installable", lambda: True)
    monkeypatch.setattr("mnemosyne.audio.mixer.mix_audio_files", mix)
    return calls


def _import(client, body: dict) -> tuple[dict, dict]:
    with client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "hello"
        resp = client.post("/api/links/import", json=body)
        assert resp.status_code == 200, resp.text
        started = resp.json()
        drain_until_job(ws, started["job_id"])
    job = client.get(f"/api/jobs/{started['job_id']}").json()
    return started, job


def _wait_jobs(client, ctx, sid):
    import time

    for _ in range(200):
        if not ctx.jobs.list(session_id=sid, active_only=True):
            return
        time.sleep(0.05)


def test_a_video_link_becomes_a_typed_transcribed_meeting(client, ctx, fake_engine, fake_fetch):
    ctx.settings.meeting_types = [
        MeetingType(name="Standup", match="standup"),
        MeetingType(name="Podcast episode", match="podcast"),
    ]
    started, job = _import(
        client, {"url": "https://www.youtube.com/watch?v=abc", "summarize": False}
    )
    assert job["status"] == "completed", job
    assert job["result"]["meeting_type"] == "Podcast episode"
    sid = started["session"]["id"]
    _wait_jobs(client, ctx, sid)
    session = client.get(f"/api/sessions/{sid}").json()
    assert session["name"] == YT["title"]
    assert session["meeting_type"] == "Podcast episode"
    assert session["transcript"]  # FakeEngine's
    assert session["status"] != "error"
    [page] = session["external_notes"]
    assert page["source"] == "Link" and page["filename"] == YT["webpage_url"]
    assert "Builders" in page["text"]
    events = client.get(f"/api/sessions/{sid}/history").json()["events"]
    imported = next(e for e in events if e["kind"] == "imported")
    assert imported["detail"]["url"] == YT["webpage_url"]
    assert fake_fetch["restricted"] is False


def test_the_channel_finds_a_type_by_its_people(client, ctx, fake_engine, fake_fetch):
    ctx.settings.meeting_types = [MeetingType(name="Builders show", match_people="Builders")]
    _, job = _import(client, {"url": "https://www.youtube.com/watch?v=abc", "summarize": False})
    assert job["result"]["meeting_type"] == "Builders show"


def test_the_model_picks_a_type_when_no_rule_does(
    client, ctx, fake_engine, fake_provider, fake_fetch
):
    ctx.settings.default_provider = "fake"
    ctx.settings.meeting_types = [MeetingType(name="Video"), MeetingType(name="1:1")]
    fake_provider.reply = '{"type": "Video", "reason": "a published video"}'
    started, job = _import(
        client, {"url": "https://www.youtube.com/watch?v=abc", "summarize": False}
    )
    assert job["result"]["meeting_type"] == "Video"
    asked = fake_provider.calls[-1]
    assert "Where the recording comes from" in asked["transcript"]
    assert "published media" in asked["system_prompt"]
    assert asked["think"] is False


def test_an_answer_naming_no_type_leaves_none(client, ctx, fake_engine, fake_provider, fake_fetch):
    ctx.settings.default_provider = "fake"
    ctx.settings.meeting_types = [MeetingType(name="Standup")]
    fake_provider.reply = '{"type": "none"}'
    started, job = _import(
        client, {"url": "https://www.youtube.com/watch?v=abc", "summarize": False}
    )
    assert job["result"]["meeting_type"] is None
    assert client.get(f"/api/sessions/{started['session']['id']}").json()["meeting_type"] == ""


def test_a_direct_file_needs_no_tool_and_is_named_from_its_tags(
    client, ctx, fake_engine, fake_fetch
):
    started, job = _import(client, {"url": "https://cdn.x.org/ep12.mp3", "summarize": False})
    assert job["status"] == "completed", job
    assert fake_fetch["ensure"] == [] and fake_fetch["probe"] == 0
    sid = started["session"]["id"]
    _wait_jobs(client, ctx, sid)
    session = client.get(f"/api/sessions/{sid}").json()
    assert session["name"] == "Episode 12"
    assert "Channel / show: Show" in session["external_notes"][0]["text"]


def test_a_name_given_is_kept(client, ctx, fake_engine, fake_fetch):
    started, _ = _import(
        client,
        {"url": "https://www.youtube.com/watch?v=abc", "name": "Mine", "summarize": False},
    )
    assert client.get(f"/api/sessions/{started['session']['id']}").json()["name"] == "Mine"


def test_a_failing_link_updates_ytdlp_once_and_tries_again(client, ctx, fake_engine, fake_fetch):
    fake_fetch["fail_probe"] = 1
    _, job = _import(client, {"url": "https://www.youtube.com/watch?v=abc", "summarize": False})
    assert job["status"] == "completed", job
    assert fake_fetch["ensure"] == [False, True]
    assert fake_fetch["probe"] == 2


def test_a_link_that_cannot_be_read_marks_the_meeting(client, ctx, fake_engine, fake_fetch):
    fake_fetch["fail_probe"] = 5
    started, job = _import(client, {"url": "https://www.youtube.com/watch?v=abc"})
    assert job["status"] == "failed"
    assert "not a bot" in job["error"]
    sid = started["session"]["id"]
    assert client.get(f"/api/sessions/{sid}").json()["status"] == "error"
    events = client.get(f"/api/sessions/{sid}/history").json()["events"]
    assert any(e["kind"] == "link_import_failed" for e in events)


def test_the_summary_follows_when_asked(client, ctx, fake_engine, fake_provider, fake_fetch):
    ctx.settings.default_provider = "fake"
    _, job = _import(client, {"url": "https://www.youtube.com/watch?v=abc", "summarize": True})
    assert job["result"]["summarize_job_id"]


def test_bad_links_are_refused_before_a_meeting_is_made(client, ctx):
    before = len(client.get("/api/sessions").json())
    resp = client.post("/api/links/import", json={"url": "file:///etc/passwd"})
    assert resp.status_code == 400
    assert len(client.get("/api/sessions").json()) == before


def test_the_tool_status(client, ctx):
    tool = client.get("/api/links/tool").json()
    assert tool["installed"] is False and tool["version"] is None and tool["bytes"] == 0


def test_link_presets_exist():
    from mnemosyne.services.meeting_type_presets import presets

    names = {p.name for p in presets()}
    assert {"Podcast episode", "Video"} <= names


@pytest.mark.anyio
async def test_a_redirect_to_a_private_address_is_refused_for_restricted_callers(
    monkeypatch, tmp_path
):
    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://127.0.0.1/secret.mp3"})

    transport = httpx.MockTransport(handler)
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=transport, **kw))
    monkeypatch.setattr(media_link, "public_host", lambda host: host != "127.0.0.1")
    with pytest.raises(LinkError, match="private"):
        await media_link.download_direct(
            "https://cdn.x.org/ep.mp3", tmp_path, lambda f: None, restricted=True
        )


@pytest.mark.anyio
async def test_a_direct_download_streams_to_disk(monkeypatch, tmp_path):
    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "audio/mpeg"}, content=b"ID3data")

    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    )
    out = await media_link.download_direct(
        "https://cdn.x.org/My%20Ep.mp3", tmp_path, lambda f: None
    )
    assert out.name == "link_My_Ep.mp3" and out.read_bytes() == b"ID3data"
