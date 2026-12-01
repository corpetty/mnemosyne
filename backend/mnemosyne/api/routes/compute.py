"""This computer's models, lent to the person's other computers (services/peer_compute.py).

Only a computer paired with this one for library sync may call these (its DESKTOP token, the
caller found as for /api/sync). Like library sync they are personal: refused on a dedicated team
server, open on a computer that hosts a team only to its owner's channels (the router's guard).
Lending reads no meetings: the caller sends its own audio and prompts. The caller is the client
of summarization/peer.py and transcription/peer.py.
"""

import asyncio
import logging
import re
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request

from ... import access, config
from ...models.base import ApiModel
from ...services import peer_compute
from ...services.sync_peers import SyncPeer
from ..auth import require_owner_channel
from ..context import AppContext, get_ctx

logger = logging.getLogger(__name__)
# Personal: on a computer that hosts a team only its owner (api/auth.py require_owner_channel).
router = APIRouter(
    prefix="/api/compute", tags=["compute"], dependencies=[Depends(require_owner_channel)]
)
ADMIN = [Depends(access.require_admin)]


class LentProvider(ApiModel):
    provider: str
    models: list[str]
    max_chars: int  # transcript characters one request may carry; 0 = no limit


class LentModels(ApiModel):
    providers: list[LentProvider]


class CompleteRequest(ApiModel):
    provider: str = ""  # blank: this computer's default provider (when lent)
    model: str = ""  # blank: that provider's default or first model
    system: str
    user: str
    think: bool = True


class CompleteResponse(ApiModel):
    text: str
    provider: str
    model: str


class TranscribeStarted(ApiModel):
    id: str


class TranscribeStatus(ApiModel):
    id: str
    state: str  # queued | running | done | failed | cancelled
    message: str
    progress: float | None
    engine: str
    error: str | None
    # When done: {segments: [TranscriptSegment + "source": kind], embeddings, dropped_echo,
    # dropped_noise}
    result: dict | None = None


def _caller(request: Request, ctx: AppContext) -> SyncPeer:
    if not config.personal_allowed(ctx.settings):
        raise HTTPException(409, "A team server does not lend its models")
    peer = ctx.sync.calling_peer(getattr(request.state, "device_id", None))
    if peer is None:
        raise HTTPException(403, "Only a computer synced with this one may use its models")
    return peer


@router.get("/models", response_model=LentModels, dependencies=ADMIN)
async def lent_models(request: Request, ctx: AppContext = Depends(get_ctx)):
    """The providers and models this computer lends, its default first."""
    _caller(request, ctx)
    return LentModels(providers=[LentProvider(**p) for p in await peer_compute.catalog(ctx)])


@router.post("/complete", response_model=CompleteResponse, dependencies=ADMIN)
async def complete(body: CompleteRequest, request: Request, ctx: AppContext = Depends(get_ctx)):
    """One chat turn with one of this computer's lent providers."""
    peer = _caller(request, ctx)
    try:
        provider = peer_compute.lend_provider(ctx, body.provider)
        model = body.model
        if not model and provider == ctx.settings.default_provider:
            model = ctx.settings.default_model
        model = await ctx.summarizer.resolve_model(provider, model)
        text = await ctx.summarizer.complete(
            body.system, body.user, provider, model, think=body.think
        )
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except httpx.HTTPError as e:
        logger.warning("Completion for %s with %s failed: %s", peer.name, body.provider, e)
        raise HTTPException(502, f"{provider} failed here: {e or type(e).__name__}") from e
    except Exception as e:  # the built-in model not starting, a provider's own error
        logger.exception("Completion for %s with %s failed", peer.name, body.provider)
        raise HTTPException(502, f"{body.provider or 'The model'} failed here: {e}") from e
    return CompleteResponse(text=text, provider=provider, model=model)


_SUFFIX = re.compile(r"^\.[A-Za-z0-9]{1,8}$")
FLUSH = 1 << 20  # bytes of an upload held before they are written


class LentSource(ApiModel):
    kind: str  # mic | system | mixed
    speaker_label: str | None = None
    suffix: str = ""  # the file's extension (".ogg"), for the decoder


class TranscribeRequest(ApiModel):
    sources: list[LentSource]
    # This computer's options for the job: language, min_speakers, max_speakers, echo_dedup,
    # echo_similarity, mic_speech_gate (peer_compute.OPTION_KEYS; others are ignored).
    options: dict[str, Any] = {}


class SourceReceived(ApiModel):
    received: int  # sources here so far
    started: bool  # every source is here: the job is queued


@router.post("/transcribe", response_model=TranscribeStarted, dependencies=ADMIN)
async def transcribe(body: TranscribeRequest, request: Request, ctx: AppContext = Depends(get_ctx)):
    """Transcribe (and diarize) audio for the calling computer with this computer's engine.
    This only makes the task: each source's file follows as the raw body of
    PUT /api/compute/transcribe/{id}/sources/{n}, written straight into the scratch folder, and
    the job is queued once all of them are here. GET /api/compute/transcribe/{id} tells how it
    goes. 409 when this computer's engine cannot do the asked language (the caller then
    transcribes itself)."""
    peer = _caller(request, ctx)
    if not body.sources or len(body.sources) > peer_compute.MAX_SOURCES:
        raise HTTPException(400, "Send one to eight sources")
    for s in body.sources:
        if s.kind not in peer_compute.SOURCE_KINDS:
            raise HTTPException(400, "Each source needs a kind: mic, system or mixed")
    options = {k: body.options[k] for k in peer_compute.OPTION_KEYS if k in body.options}
    reason = peer_compute.language_refusal(ctx, options.get("language"))
    if reason:
        raise HTTPException(409, reason)
    task = ctx.compute_host.new_task(
        peer,
        [{"kind": s.kind, "speaker_label": s.speaker_label} for s in body.sources],
        options,
        [s.suffix if _SUFFIX.match(s.suffix) else ".audio" for s in body.sources],
    )
    return TranscribeStarted(id=task.id)


@router.put("/transcribe/{task_id}/sources/{n}", response_model=SourceReceived, dependencies=ADMIN)
async def transcribe_source(
    task_id: str, n: int, request: Request, ctx: AppContext = Depends(get_ctx)
):
    """One source's audio, the raw request body, streamed into this computer's scratch folder
    (never spooled whole in memory or /tmp). The last one queues the job."""
    peer = _caller(request, ctx)
    host = ctx.compute_host
    task = host.get(task_id, peer)
    if task is None:
        raise HTTPException(404, "No such transcription")
    if task.job_id or not 0 <= n < len(task.files) or n in task.received:
        raise HTTPException(409, "That source is here already, or there is no such source")
    path = task.files[n]
    try:
        with path.open("wb") as out:
            buf = bytearray()
            async for chunk in request.stream():
                buf += chunk
                if len(buf) >= FLUSH:
                    await asyncio.to_thread(out.write, bytes(buf))
                    buf.clear()
                    host.touch(task)
            if buf:
                await asyncio.to_thread(out.write, bytes(buf))
    except BaseException:  # the caller went away mid-upload, or stopped: nothing will follow
        await host.cancel(task)
        raise
    task.received.add(n)
    host.touch(task)
    if len(task.received) == len(task.files):
        host.start(task)
        logger.info("Transcribing %d source(s) for %s", len(task.files), peer.name)
    return SourceReceived(received=len(task.received), started=bool(task.job_id))


@router.get("/transcribe/{task_id}", response_model=TranscribeStatus, dependencies=ADMIN)
async def transcribe_status(task_id: str, request: Request, ctx: AppContext = Depends(get_ctx)):
    peer = _caller(request, ctx)
    task = ctx.compute_host.get(task_id, peer)
    if task is None:
        raise HTTPException(404, "No such transcription")
    return TranscribeStatus(**ctx.compute_host.status(task))


@router.delete("/transcribe/{task_id}", dependencies=ADMIN)
async def transcribe_cancel(task_id: str, request: Request, ctx: AppContext = Depends(get_ctx)):
    """Stop it (when it still runs) and forget it with its result."""
    peer = _caller(request, ctx)
    task = ctx.compute_host.get(task_id, peer)
    if task is None:
        raise HTTPException(404, "No such transcription")
    await ctx.compute_host.cancel(task)
    return {"ok": True}
