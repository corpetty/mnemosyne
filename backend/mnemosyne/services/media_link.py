"""A meeting from a media link: a YouTube video, a podcast episode, a talk, a direct audio file.

`POST /api/links/import` makes the meeting at once and runs one `import_link` job:

1. The link is looked at. A direct audio or video file (a podcast's enclosure, `...mp3`) is
   downloaded as it is, with no tool; anything else goes through yt-dlp (services/media_tool.py,
   installed on first use, kept up to date), which also gives the title, channel, description and
   chapters. Playlists, feeds and live streams are refused.
2. The meeting is named after the title, the audio is downloaded, mixed, sealed and logged like an
   imported file (`imported`, with `url`), and the page's details go in as the meeting's
   "Link" notes (ExternalNotes, `source` LINK, `filename` = the link), which the summary reads as
   context and which travel with the meeting like other notes.
3. It is transcribed (an ordinary `transcribe` job, so its progress shows as usual).
4. Its meeting type is worked out: the rules first (a type whose words are in the title, or whose
   people include the channel), else the default model once, with the page's details and the
   transcript's opening (type_suggest's prompt). Unlike a recording's suggestion it is SET, since
   nobody is there to answer; "none" stays none and the user can change it.
5. It is summarized when a summary model answers (with the type's style and sections).

On a computer that hosts a team, callers other than its owner may not reach private addresses:
direct downloads are checked at every redirect, and yt-dlp runs without its generic extractor
(arbitrary pages) for them.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import socket
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import unquote, urljoin, urlparse

from . import history, media_tool
from .external_notes import LINK  # ExternalNotes.source of the page's details

if TYPE_CHECKING:
    from ..api.context import AppContext
    from ..jobs import JobContext

logger = logging.getLogger(__name__)

MAX_SECONDS = 8 * 3600  # longer than any meeting we would transcribe in one go
MAX_BYTES = 4 * 1024**3
DIRECT_EXTENSIONS = {
    ".mp3", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".wav", ".flac", ".webm", ".mp4", ".m4v",
    ".mkv", ".mov", ".aiff", ".aif",
}  # fmt: skip
FEED_EXTENSIONS = {".rss", ".xml", ".atom"}
PROBE_TIMEOUT = 180.0
_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


class LinkError(Exception):
    """A link that cannot be imported, said for the person who pasted it."""


@dataclass
class MediaInfo:
    url: str
    title: str = ""
    channel: str = ""  # uploader, channel or podcast
    description: str = ""
    duration: float | None = None
    upload_date: str = ""  # YYYY-MM-DD
    site: str = ""  # yt-dlp's extractor ("Youtube"), or "" for a direct file
    chapters: list[tuple[float, str]] = field(default_factory=list)
    direct: bool = False
    raw: dict | None = None  # yt-dlp's info, given back to it for the download


# ---- the link --------------------------------------------------------------------


def check_url(url: str) -> str:
    url = (url or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise LinkError("Paste a link that starts with http:// or https://")
    if Path(parsed.path).suffix.lower() in FEED_EXTENSIONS:
        raise LinkError("That is a podcast feed: paste the link of one episode")
    return url


def is_direct(url: str) -> bool:
    return Path(urlparse(url).path).suffix.lower() in DIRECT_EXTENSIONS


def public_host(host: str) -> bool:
    """Every address the host has is a public one (not loopback, private, link-local...)."""
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError as e:
        raise LinkError(f"Could not find {host}") from e
    for info in infos:
        addr = ipaddress.ip_address(info[4][0].split("%", 1)[0])
        if not addr.is_global:
            return False
    return bool(infos)


def _require_public(url: str) -> None:
    host = urlparse(url).hostname or ""
    if not public_host(host):
        raise LinkError("Links to private or local addresses are not allowed here")


def _mmss(seconds: float) -> str:
    s = int(seconds)
    if s >= 3600:
        return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"
    return f"{s // 60}:{s % 60:02d}"


def from_ytdlp(url: str, data: dict) -> MediaInfo:
    """yt-dlp's JSON for one item."""
    if data.get("_type") == "playlist" or data.get("entries") is not None:
        raise LinkError("That is a playlist or a channel: paste the link of one episode or video")
    if data.get("is_live") or data.get("live_status") in ("is_live", "is_upcoming"):
        raise LinkError("That is a live stream: import it once it has ended")
    date = str(data.get("upload_date") or "")
    chapters = [
        (float(c.get("start_time") or 0), str(c.get("title") or "").strip())
        for c in data.get("chapters") or []
        if isinstance(c, dict) and c.get("title")
    ]
    return MediaInfo(
        url=data.get("webpage_url") or url,
        title=str(data.get("title") or data.get("fulltitle") or "").strip(),
        channel=str(
            data.get("series") or data.get("channel") or data.get("uploader") or ""
        ).strip(),
        description=str(data.get("description") or "").strip(),
        duration=float(data["duration"]) if data.get("duration") else None,
        upload_date=f"{date[:4]}-{date[4:6]}-{date[6:8]}" if len(date) == 8 else "",
        site=str(data.get("extractor_key") or data.get("extractor") or ""),
        chapters=chapters,
        raw=data,
    )


def describe(info: MediaInfo) -> str:
    """The page's details as the meeting's "Link" notes (what the summary reads)."""
    lines = [f"Title: {info.title}"] if info.title else []
    if info.channel:
        lines.append(f"Channel / show: {info.channel}")
    if info.site:
        lines.append(f"Site: {info.site}")
    if info.upload_date:
        lines.append(f"Published: {info.upload_date}")
    if info.duration:
        lines.append(f"Length: {_mmss(info.duration)}")
    lines.append(f"Link: {info.url}")
    if info.chapters:
        lines.append("\nChapters:")
        lines += [f"- {_mmss(at)} {title}" for at, title in info.chapters]
    if info.description:
        lines += ["\nDescription:", info.description[:20000]]
    return "\n".join(lines)


# ---- fetching --------------------------------------------------------------------


async def _run_tool(app: AppContext, args: list[str], on_line=None, timeout=None) -> list[str]:
    """Run yt-dlp; its stdout lines. Raises LinkError with its last error lines."""
    data_dir = app.settings.data_dir
    proc = await asyncio.create_subprocess_exec(
        str(media_tool.program(data_dir)),
        "--ignore-config",
        "--no-warnings",
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.DEVNULL,
        env=media_tool.env(data_dir),
    )
    assert proc.stdout is not None and proc.stderr is not None
    out: list[str] = []
    err: list[str] = []

    async def read_out():
        async for raw in proc.stdout:
            line = raw.decode(errors="replace").rstrip()
            out.append(line)
            if on_line is not None:
                on_line(line)

    async def read_err():
        async for raw in proc.stderr:
            line = raw.decode(errors="replace").rstrip()
            if line:
                err[:] = (err + [line])[-10:]

    try:
        await asyncio.wait_for(asyncio.gather(read_out(), read_err(), proc.wait()), timeout)
    except (TimeoutError, asyncio.CancelledError):
        proc.kill()
        await proc.wait()
        raise
    if proc.returncode != 0:
        said = [ln.removeprefix("ERROR: ") for ln in err if ln.startswith("ERROR")] or err
        raise LinkError(" ".join(said[-2:])[:400] or "yt-dlp could not read the link")
    return out


def _tool_args(restricted: bool) -> list[str]:
    return ["--use-extractors", "default,-generic"] if restricted else []


async def probe(app: AppContext, url: str, restricted: bool = False) -> MediaInfo:
    """What the link is (yt-dlp), without downloading it."""
    out = await _run_tool(
        app,
        [*_tool_args(restricted), "--no-playlist", "--dump-single-json", "--skip-download", url],
        timeout=PROBE_TIMEOUT,
    )
    try:
        data = json.loads("\n".join(out))
    except ValueError as e:
        raise LinkError("yt-dlp gave an answer that could not be read") from e
    return from_ytdlp(url, data)


async def download_tool(
    app: AppContext, info: MediaInfo, folder: Path, progress, restricted: bool = False
) -> Path:
    """The best audio yt-dlp finds (no conversion: our mixer decodes it)."""
    folder.mkdir(parents=True, exist_ok=True)
    info_file = folder / "link_info.json"
    info_file.write_text(json.dumps(info.raw or {}))
    found: list[str] = []

    def on_line(line: str) -> None:
        if line.startswith("progress:"):
            try:
                progress(float(line.split(":", 1)[1].strip().rstrip("%")) / 100)
            except ValueError:
                pass
        elif line.startswith("file:"):
            found.append(line.split(":", 1)[1].strip())

    try:
        await _run_tool(
            app,
            [
                *_tool_args(restricted),
                "--load-info-json",
                str(info_file),
                "-f",
                "bestaudio/best",
                "-o",
                str(folder / "link_media.%(ext)s"),
                "--no-mtime",
                "--no-part",
                "--newline",
                "--progress",  # --print implies --quiet, which hides progress
                "--progress-template",
                "download:progress:%(progress._percent_str)s",
                "--print",
                "after_move:file:%(filepath)s",
                "--max-filesize",
                str(MAX_BYTES),
            ],  # fmt: skip
            on_line=on_line,
        )
    finally:
        info_file.unlink(missing_ok=True)
    path = Path(found[-1]) if found else None
    if path is None or not path.is_file():
        files = sorted(folder.glob("link_media.*"))
        path = files[-1] if files else None
    if path is None or path.stat().st_size == 0:
        raise LinkError("yt-dlp finished without any audio")
    return path


async def download_direct(url: str, folder: Path, progress, restricted: bool = False) -> Path:
    """A file at the link itself, streamed to disk (redirects checked one by one)."""
    import httpx

    folder.mkdir(parents=True, exist_ok=True)
    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0), follow_redirects=False) as client:
        for _ in range(10):
            if restricted:
                await asyncio.to_thread(_require_public, url)
            async with client.stream("GET", url, headers={"User-Agent": "Mnemosyne"}) as r:
                if r.is_redirect and "location" in r.headers:
                    url = urljoin(url, r.headers["location"])
                    if urlparse(url).scheme not in ("http", "https"):
                        raise LinkError("The link redirects somewhere that is not a web address")
                    continue
                if r.status_code != 200:
                    raise LinkError(f"The server answered {r.status_code}")
                kind = r.headers.get("content-type", "").split(";")[0].strip().lower()
                if kind.startswith("text/"):
                    raise LinkError("The link is a page, not an audio or video file")
                total = int(r.headers.get("content-length") or 0)
                if total > MAX_BYTES:
                    raise LinkError("The file is too large")
                name = unquote(Path(urlparse(url).path).name) or "media"
                dest = folder / ("link_" + (_SAFE.sub("_", name) or "media"))
                got = 0
                with dest.open("wb") as f:
                    async for chunk in r.aiter_bytes(1024 * 1024):
                        got += len(chunk)
                        if got > MAX_BYTES:
                            raise LinkError("The file is too large")
                        f.write(chunk)
                        if total:
                            progress(got / total)
                if got == 0:
                    dest.unlink(missing_ok=True)
                    raise LinkError("The file at the link is empty")
                return dest
    raise LinkError("The link redirects too many times")


def file_tags(path: Path) -> dict[str, str]:
    """title / artist / album from a downloaded file's own tags (ffprobe), when it has any."""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format_tags", "-of", "json", str(path)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        tags = json.loads(out.stdout or "{}").get("format", {}).get("tags", {})
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
    return {k.lower(): str(v).strip() for k, v in tags.items() if isinstance(v, str)}


# ---- the meeting type ------------------------------------------------------------


def _rule_type(app: AppContext, info: MediaInfo):
    from .meeting_types import available_types, match_type

    people = [info.channel] if info.channel else []
    return match_type(info.title, available_types(app.settings), people=people)


async def discern_type(app: AppContext, session_id: str, info: MediaInfo) -> str | None:
    """Give the meeting a type when it has none: rules, else the default model once. The type it
    has then, or None. Never raises."""
    from ..summarization.privacy import is_cloud
    from .meeting_types import NONE, available_types
    from .prefs import for_meeting
    from .type_suggest import suggest

    try:
        session = app.repo.get(session_id)
        if session is None:
            return None
        if session.meeting_type:  # the title already said (named), or the person chose
            return session.meeting_type if session.meeting_type != NONE else None
        kind = _rule_type(app, info)
        if kind is not None:
            app.sessions.set_meeting_type(session_id, kind.name)
            return kind.name
        types = available_types(app.settings)
        if not types:
            return None
        st = for_meeting(app, session)
        if session.local_only and is_cloud(st.default_provider):
            return None

        async def complete(system: str, user: str) -> str:
            page = describe(info)[:3000]
            return await app.summarizer.complete(
                system + LINK_HINT,
                f"{user}\n\nWhere the recording comes from:\n{page}",
                st.default_provider,
                st.default_model,
                think=False,
            )

        found = await suggest(complete, session_id, types, session.transcript)
        if found is None or (app.repo.get(session_id) or session).meeting_type:
            return None
        app.sessions.set_meeting_type(session_id, found.name)
        history.log(app, session_id, "meeting_type_chosen", name=found.name, reason=found.reason)
        return found.name
    except Exception:
        logger.warning("No meeting type for the link import %s", session_id, exc_info=True)
        return None


LINK_HINT = (
    "\nThe recording is not a live meeting but published media (a video, podcast episode or talk);"
    " its page's details follow the transcript. Pick a type only when it clearly fits."
)


# ---- the job ---------------------------------------------------------------------


async def _can_summarize(app: AppContext) -> bool:
    try:
        await asyncio.wait_for(
            app.summarizer.resolve_model(app.settings.default_provider, app.settings.default_model),
            timeout=5,
        )
        return True
    except Exception:
        return False


def import_runner(
    app: AppContext,
    session_id: str,
    url: str,
    *,
    keep_name: bool = False,
    summarize: bool | None = None,
    restricted: bool = False,
):
    """The `import_link` job. `keep_name`: the person named the meeting; `summarize`: None =
    when a summary model answers."""
    from ..audio.mixer import mix_audio_files
    from ..models.session import ExternalNotes, Recording, SessionStatus
    from .encryption import seal_session_audio
    from .pipeline import transcribe_session

    async def run(ctx: JobContext) -> dict:
        folder = app.settings.recordings_dir / session_id
        data_dir = app.settings.data_dir
        updated = False

        def report(message: str, fraction: float) -> None:
            ctx.update(message, min(0.08, fraction * 0.08))

        try:
            ctx.update("Looking at the link", 0.01)
            if is_direct(url):
                info = MediaInfo(url=url, direct=True)
            else:
                updated = await media_tool.ensure(data_dir, report)
                ctx.update("Looking at the link", 0.09)
                try:
                    info = await probe(app, url, restricted)
                except LinkError:
                    if updated or not await media_tool.ensure(data_dir, report, update=True):
                        raise
                    updated = True
                    info = await probe(app, url, restricted)
            if info.duration and info.duration > MAX_SECONDS:
                raise LinkError(f"It is {_mmss(info.duration)} long; the limit is 8 hours")
            if info.title and not keep_name:
                app.sessions.rename_session(session_id, info.title[:200])

            def progress(fraction: float) -> None:
                ctx.update(f"Downloading ({fraction:.0%})", 0.1 + 0.6 * max(0.0, min(fraction, 1)))

            ctx.update("Downloading", 0.1)
            if info.direct:
                saved = await download_direct(url, folder, progress, restricted)
                tags = await asyncio.to_thread(file_tags, saved)
                info.title = tags.get("title", "")
                info.channel = tags.get("album") or tags.get("artist", "")
                if not keep_name:
                    title = info.title or Path(saved.name).stem.removeprefix("link_")
                    app.sessions.rename_session(session_id, title[:200])
            else:
                try:
                    saved = await download_tool(app, info, folder, progress, restricted)
                except LinkError:
                    if updated or not await media_tool.ensure(data_dir, report, update=True):
                        raise
                    saved = await download_tool(app, info, folder, progress, restricted)

            ctx.update("Preparing the audio", 0.72)
            try:
                mixed = await asyncio.to_thread(
                    mix_audio_files, [saved], folder / "import_mixed.ogg"
                )
            except Exception as e:
                raise LinkError(f"Could not decode the audio: {e}") from e
            name = info.title or saved.name
            app.sessions.set_audio(
                session_id,
                str(mixed),
                [Recording(source="import", device_id=-1, device_name=name, path=str(saved))],
            )
            seconds = await asyncio.to_thread(history.measure, Path(mixed), None)
            await asyncio.to_thread(seal_session_audio, app, session_id)
            app.sessions.set_status(session_id, SessionStatus.CREATED)
            history.log(
                app,
                session_id,
                "imported",
                0,
                file=name,
                url=info.url,
                offset=0.0,
                seconds=round(seconds, 1) if seconds is not None else None,
            )
            app.repo.add_external_notes(
                session_id, ExternalNotes(source=LINK, text=describe(info), filename=info.url)
            )
            app.bus.publish({"type": "assets", "session_id": session_id})
        except LinkError as e:
            _failed(app, session_id, url, str(e))
            raise
        except asyncio.CancelledError:
            _failed(app, session_id, url, "stopped")
            raise
        except Exception as e:
            logger.warning("Link import of %s failed", url, exc_info=True)
            _failed(app, session_id, url, str(e))
            raise

        ctx.update("Transcribing", 0.75)
        job = app.jobs.submit(
            "transcribe", transcribe_session(app, session_id, summarize=False), session_id
        )
        try:
            done = await app.jobs.wait(job.id)
        except asyncio.CancelledError:
            await app.jobs.cancel(job.id)
            raise
        if done is None or done.status != "completed":
            raise RuntimeError(f"Transcription did not finish: {done.error if done else 'gone'}")

        ctx.update("Working out the meeting type", 0.95)
        kind = await discern_type(app, session_id, info)
        summary_job = None
        if summarize if summarize is not None else await _can_summarize(app):
            from .pipeline import summarize_session

            summary_job = app.jobs.submit(
                "summarize", summarize_session(app, session_id), session_id=session_id
            ).id
        ctx.update("Imported", 1.0)
        return {
            "title": info.title,
            "meeting_type": kind,
            "transcribe_job_id": job.id,
            "summarize_job_id": summary_job,
        }

    return run


def _failed(app: AppContext, session_id: str, url: str, error: str) -> None:
    from ..models.session import SessionStatus

    try:
        app.sessions.set_status(session_id, SessionStatus.ERROR)
    except Exception:
        pass
    history.log(app, session_id, "link_import_failed", url=url, error=error[:400])
