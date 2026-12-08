"""Summarization service managing providers and model selection."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections import OrderedDict
from collections.abc import Callable

from ..config import Settings, TypeSection
from ..models.session import ActionItem, ClientFact, SummaryData
from ..summarization.anthropic_provider import AnthropicProvider
from ..summarization.ollama import OllamaProvider
from ..summarization.openai_provider import OpenAIProvider
from ..summarization.prompts import (
    extract_json,
    get_system_prompt,
    mmss,
    parse_seconds,
    parse_summary_response,
    part_payload,
    partial_instructions,
    reduce_system_prompt,
    snap_chapters,
    snap_item_times,
    split_lines,
    transcript_lines,
)
from ..summarization.provider import SummarizationProvider, think_kwargs
from ..summarization.vllm import VLLMProvider

logger = logging.getLogger(__name__)


class SummarizationService:
    chunk_chars = 0  # 0: never split (see Settings.summary_chunk_chars)
    # Names to hide from cloud providers when cloud_redaction is on; set by AppContext.
    name_source: Callable[[], list[str]] | None = None
    # The `peer:<id>` providers of the computers paired for library sync
    # (services/peer_compute.py PeerProviders); set by AppContext.
    peer_source: Callable[[], dict[str, SummarizationProvider]] | None = None

    PARTS_KEPT = 64

    def __init__(self, settings: Settings | None = None):
        # This computer's own providers; `providers` adds the paired computers' (peer_source).
        self.local_providers: dict[str, SummarizationProvider] = {}
        # Replies for parts of long meetings: summarizing again after one part failed (or
        # with a different style of merge) does not redo the parts that came back.
        self._parts: OrderedDict[str, str] = OrderedDict()
        self.chunk_chars = settings.summary_chunk_chars if settings is not None else 0
        if settings is not None:
            self._init_providers(settings)

    @property
    def providers(self) -> dict[str, SummarizationProvider]:
        """Every provider a request may name: this computer's, then each paired computer's."""
        peers = self.peer_source() if self.peer_source is not None else {}
        return {**self.local_providers, **peers} if peers else self.local_providers

    @providers.setter
    def providers(self, value: dict[str, SummarizationProvider]) -> None:
        self.local_providers = value

    def _init_providers(self, settings: Settings) -> None:
        own = self.local_providers
        own["ollama"] = OllamaProvider(base_url=settings.ollama_url)
        own["vllm"] = VLLMProvider(base_url=settings.vllm_url)
        # With cloud models off, no cloud provider exists to be picked by a setting, a meeting
        # type or a request.
        cloud = settings.cloud_models
        if cloud and settings.openai_api_key:
            own["openai"] = OpenAIProvider(api_key=settings.openai_api_key)
        if cloud and settings.anthropic_api_key:
            own["anthropic"] = AnthropicProvider(api_key=settings.anthropic_api_key)
        from ..summarization.retry import RetryingProvider

        for name in list(own):
            own[name] = RetryingProvider(own[name])
        # The built-in model (services/local_llm.py). Not retried: on a CPU one request can run
        # for minutes, and a retry would start it over.
        from ..services.local_llm import manager
        from ..summarization.local import LocalProvider

        own["local"] = LocalProvider(manager(settings.models_dir))
        if settings.cloud_redaction:
            from ..summarization.privacy import CLOUD_PROVIDERS, RedactingProvider

            for name in CLOUD_PROVIDERS & set(own):
                own[name] = RedactingProvider(
                    own[name], lambda: self.name_source() if self.name_source else []
                )
        from .. import demo

        if demo.enabled():
            self.local_providers = {"demo": demo.DemoProvider()}

    async def list_all_models(self) -> list[dict]:
        """Every provider with its models, asked at the same time (a paired computer that
        does not answer must not hold up the others)."""
        providers = self.providers
        listed = await asyncio.gather(*(p.list_models() for p in providers.values()))
        return [
            {"provider": name, "label": getattr(p, "label", "") or name, "models": models}
            for (name, p), models in zip(providers.items(), listed, strict=True)
        ]

    async def resolve_model(self, provider_name: str, model: str = "") -> str:
        """The model to use: `model` itself, or the provider's first one."""
        provider = self.providers.get(provider_name)
        if provider is None:
            raise ValueError(f"Provider '{provider_name}' not available")
        if model:
            return model
        models = await provider.list_models()
        if not models:
            raise ValueError(f"No models available from provider '{provider_name}'")
        return models[0]

    async def complete(
        self, system: str, user: str, provider_name: str, model: str = "", think: bool = True
    ) -> str:
        """One chat turn with a configured provider (first model if none given). think=False:
        no reasoning first, where the model can switch it (provider.py)."""
        model = await self.resolve_model(provider_name, model)
        return await self.providers[provider_name].complete(
            system, user, model, **think_kwargs(think)
        )

    async def summarize(
        self,
        segments: list[dict],
        provider_name: str = "ollama",
        model: str = "",
        style: str = "meeting",
        instructions: str = "",
        on_progress: Callable[[str], None] | None = None,
        sections: list[TypeSection] | None = None,
    ) -> dict:
        """`sections`: extra parts of the summary (the meeting type's, series memory's)."""
        provider = self.providers.get(provider_name)
        if provider is None:
            available = list(self.providers.keys())
            raise ValueError(f"Provider '{provider_name}' not available. Available: {available}")

        if not model:
            models = await provider.list_models()
            if not models:
                raise ValueError(f"No models available from provider '{provider_name}'")
            model = models[0]

        lines = transcript_lines(segments)
        starts = [float(seg["start"]) for seg in segments]
        prepare = getattr(provider, "prepare", None)  # a paired computer's: fetch its limits
        if callable(prepare):
            await prepare()
        budget = self.budget(provider, model)
        ranges = (
            split_lines(lines, budget)
            if budget and sum(len(x) + 1 for x in lines) > budget
            else [(0, len(lines))]
        )
        logger.info(
            "Summarizing with %s/%s style=%s (%d segments, %d part(s))",
            provider_name,
            model,
            style,
            len(segments),
            len(ranges),
        )
        if len(ranges) == 1:
            system_prompt = get_system_prompt(
                len(segments), style=style, extra=instructions, sections=sections
            )
            raw = await provider.summarize("\n".join(lines), model, system_prompt)
            summary, data = parse_summary_response(raw, style=style, sections=sections)
        else:
            summary, data = await self._summarize_in_parts(
                provider,
                model,
                segments,
                lines,
                ranges,
                style,
                instructions,
                on_progress,
                sections,
            )
        data.chapters = snap_chapters(data.chapters, starts)
        snap_item_times(data, starts)
        data.provider, data.model = provider_name, model
        return {"summary": summary, "data": data, "provider": provider_name, "model": model}

    def budget(self, provider, model: str = "") -> int:
        """Transcript characters per request (0: no limit): `summary_chunk_chars`, or less when
        the provider says its context holds less (`max_chars`, the built-in model; for a paired
        computer's, `max_chars_for(model)`)."""
        per_model = getattr(provider, "max_chars_for", None)
        own = per_model(model) if callable(per_model) else getattr(provider, "max_chars", 0)
        limits = [n for n in (self.chunk_chars, own) if n]
        return min(limits) if limits else 0

    async def _summarize_in_parts(
        self,
        provider,
        model,
        segments,
        lines,
        ranges,
        style,
        instructions,
        on_progress,
        sections=None,
    ) -> tuple[str, SummaryData]:
        """Map: summarize each part on its own. Reduce: merge the partial JSONs."""
        parts = []
        total = len(ranges)
        for n, (a, b) in enumerate(ranges, start=1):
            if on_progress:
                on_progress(f"Summarizing part {n} of {total}")
            start, end = mmss(segments[a]["start"]), mmss(segments[b - 1]["end"])
            system = get_system_prompt(
                b - a,
                style=style,
                extra=f"{instructions}\n{partial_instructions(n, total, start, end)}",
                sections=sections,
            )
            raw = await self._summarize_part(provider, model, system, "\n".join(lines[a:b]))
            summary, data = parse_summary_response(raw, style=style, sections=sections)
            parts.append(part_payload(n, start, end, summary, data))
        return await self._merge(provider, model, parts, style, instructions, on_progress, sections)

    async def _summarize_part(self, provider, model: str, system: str, text: str) -> str:
        key = hashlib.sha256(
            "\0".join((getattr(provider, "name", ""), model, system, text)).encode()
        ).hexdigest()
        if (raw := self._parts.get(key)) is not None:
            self._parts.move_to_end(key)
            return raw
        raw = await provider.summarize(text, model, system)
        self._parts[key] = raw
        while len(self._parts) > self.PARTS_KEPT:
            self._parts.popitem(last=False)
        return raw

    async def _merge(
        self, provider, model, parts, style, instructions, on_progress, sections=None
    ) -> tuple[str, SummaryData]:
        """Merge partial notes into one summary. When the notes themselves exceed the
        budget (very long meetings), merge them in groups first, then merge the groups."""
        budget = self.budget(provider, model)
        groups = _group_parts(parts, budget) if budget else [parts]
        if len(groups) > 1:
            merged = []
            for n, group in enumerate(groups, start=1):
                if len(group) == 1:
                    merged.append({**group[0], "part": n})
                    continue
                summary, data = await self._reduce_once(
                    provider, model, group, style, instructions, on_progress, sections
                )
                merged.append(part_payload(n, group[0]["from"], group[-1]["to"], summary, data))
            return await self._merge(
                provider, model, merged, style, instructions, on_progress, sections
            )
        return await self._reduce_once(
            provider, model, parts, style, instructions, on_progress, sections
        )

    async def _reduce_once(
        self, provider, model, parts, style, instructions, on_progress, sections=None
    ) -> tuple[str, SummaryData]:
        if on_progress:
            on_progress(f"Merging {len(parts)} parts")
        raw = await provider.complete(
            reduce_system_prompt(style, instructions, sections),
            json.dumps(parts, ensure_ascii=False, indent=1),
            model,
        )
        summary, data = parse_summary_response(raw, style=style, sections=sections)
        if extract_json(raw) is None or not summary:
            logger.warning("Merge step returned no usable JSON; merging parts directly")
            return merge_parts(parts, style, sections)
        if not data.chapters:
            data.chapters = merge_parts(parts, style)[1].chapters
        return summary, data


def _group_parts(parts: list[dict], budget: int) -> list[list[dict]]:
    """Consecutive groups whose JSON stays under `budget`, each with at least two parts
    when possible, so every round of merging shrinks the list."""
    groups: list[list[dict]] = [[]]
    size = 0
    for p in parts:
        cost = len(json.dumps(p, ensure_ascii=False, indent=1))
        if groups[-1] and size + cost > budget and len(groups[-1]) >= 2:
            groups.append([])
            size = 0
        groups[-1].append(p)
        size += cost
    return groups


def merge_parts(
    parts: list[dict], style: str, sections: list[TypeSection] | None = None
) -> tuple[str, SummaryData]:
    """Deterministic fallback: concatenate the partial notes, dropping duplicates."""
    from .tasks import same_item

    def unique(items: list[str]) -> list[str]:
        out: list[str] = []
        for x in items:
            if not any(same_item(x, y) for y in out):
                out.append(x)
        return out

    def unique_timed(key: str) -> tuple[list[str], list[float | None]]:
        texts: list[str] = []
        times: list[float | None] = []
        for item in (i for p in parts for i in p[key]):
            if not any(same_item(item["text"], t) for t in texts):
                texts.append(item["text"])
                times.append(parse_seconds(item.get("at")))
        return texts, times

    summary = "\n\n".join(f"**{p['from']}–{p['to']}.** {p['summary']}" for p in parts)
    actions: list[ActionItem] = []
    for p in parts:
        for a in p["action_items"]:
            label = a.get("continues") or ""  # a hint for the pipeline (ActionItem._continues)
            twin = next((b for b in actions if same_item(a["text"], b.text)), None)
            if twin is None:
                at = parse_seconds(a.get("at"))
                item = ActionItem(text=a["text"], owner=a.get("owner"), at=at)
                item._continues = label
                actions.append(item)
            elif label and not twin._continues:
                twin._continues = label
    raw_chapters = json.dumps(
        {"summary": "x", "chapters": [c for p in parts for c in p["chapters"]]}
    )
    decisions, decision_at = unique_timed("decisions")
    questions, question_at = unique_timed("open_questions")
    facts: list[ClientFact] = []
    for p in parts:
        for f in p.get("client_facts", []):
            if not any(f["kind"] == g.kind and same_item(f["text"], g.text) for g in facts):
                facts.append(
                    ClientFact(kind=f["kind"], text=f["text"], at=parse_seconds(f.get("at")))
                )
    return summary, SummaryData(
        style=style,
        topics=unique([t for p in parts for t in p["topics"]])[:8],
        decisions=decisions,
        decision_at=decision_at,
        action_items=actions,
        open_questions=questions,
        question_at=question_at,
        chapters=parse_summary_response(raw_chapters)[1].chapters,
        client_facts=facts,
        sections=merge_sections(parts, sections),
    )


def merge_sections(parts: list[dict], specs: list[TypeSection] | None) -> list:
    """The parts' sections joined: list items and people's points without repeats, each
    criterion's last score, texts one after another."""
    from ..summarization.prompts import parse_section
    from .tasks import same_item

    out = []
    for spec in specs or []:
        merged = parse_section(spec, None)
        for p in parts:
            sec = parse_section(spec, (p.get("sections") or {}).get(spec.key))
            if spec.kind == "text":
                if sec.text:
                    merged.text = f"{merged.text}\n{sec.text}".strip()
            elif spec.kind == "list":
                for e in sec.entries:
                    if not any(same_item(e.text, f.text) for f in merged.entries):
                        merged.entries.append(e)
            else:
                for e in sec.entries:
                    twin = next(
                        (f for f in merged.entries if f.label.casefold() == e.label.casefold()),
                        None,
                    )
                    if twin is None:
                        merged.entries.append(e)
                    elif spec.kind == "per_person":
                        twin.items += [i for i in e.items if i not in twin.items]
                    else:  # scorecard: the later part's rating
                        twin.score, twin.text = e.score or twin.score, e.text or twin.text
        out.append(merged)
    return out
