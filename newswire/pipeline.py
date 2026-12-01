"""End-to-end orchestration pipeline: poll -> filter -> Pass A -> fuse -> Pass B -> deliver."""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime
from typing import Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from .config import NewswireConfig
from .fetcher import FeedFetcher
from .filters import evaluate_article
from .models import (
    BriefingDocument,
    BriefingRecord,
    BriefingSource,
    BriefItem,
    DeliverySummary,
    FusedCluster,
    HeadlineItem,
    SourcePollResult,
    StoredArticle,
    TriageResult,
)
from .prompts import build_editor_prompts, build_triage_prompts, extract_json_object
from .sources import SourceSpec, get_source, get_source_name
from .storage import NewswireStorage

logger = logging.getLogger(__name__)

_ModelT = TypeVar("_ModelT", bound=BaseModel)

MessageSender = Callable[[str, str], Awaitable[bool]]


class LLMCaller(Protocol):
    """Runtime-agnostic LLM invocation interface (implemented in main.py via AstrBot Context)."""

    async def generate(
        self,
        *,
        provider_id: str | None,
        system_prompt: str,
        prompt: str,
    ) -> str: ...


def fuse_clusters(
    triage: TriageResult,
    articles_by_id: dict[int, StoredArticle],
    *,
    high_budget_count: int,
    max_clusters: int,
    source_map: Mapping[str, SourceSpec] | None = None,
) -> list[FusedCluster]:
    """Fuse multi-source RSS content & cover images per cluster using tiered character budgets."""
    sorted_clusters = sorted(triage.clusters, key=lambda c: c.score, reverse=True)
    fused: list[FusedCluster] = []
    used_article_ids: set[int] = set()
    used_cluster_ids: set[int] = set()
    next_fallback_cid = 1

    for raw_cluster in sorted_clusters:
        if len(fused) >= max_clusters:
            break

        cluster_articles: list[StoredArticle] = []
        for aid in raw_cluster.article_ids:
            if aid in used_article_ids:
                continue
            art = articles_by_id.get(aid)
            if art is not None:
                cluster_articles.append(art)
                used_article_ids.add(aid)

        if not cluster_articles:
            continue

        cid = raw_cluster.cluster_id
        if cid <= 0 or cid in used_cluster_ids:
            while next_fallback_cid in used_cluster_ids:
                next_fallback_cid += 1
            cid = next_fallback_cid
        used_cluster_ids.add(cid)

        # Rank sources by content completeness priority, then body length, then recency
        def _content_rank(art: StoredArticle) -> tuple[int, int, int]:
            spec = get_source(art.source_key, source_map)
            prio = spec.content_priority if spec else 0
            body_len = len(art.content_text or art.summary_text)
            return (prio, body_len, art.published_ts)

        ranked_for_body = sorted(cluster_articles, key=_content_rank, reverse=True)
        is_high_tier = len(fused) < high_budget_count
        primary_limit = 1800 if is_high_tier else 700
        secondary_limit = 350 if is_high_tier else 200
        total_limit = 2400 if is_high_tier else 1000

        parts: list[str] = []
        total_chars = 0
        for idx, art in enumerate(ranked_for_body):
            src_name = get_source_name(art.source_key, source_map)
            body = (art.content_text or art.summary_text).strip()
            limit = primary_limit if idx == 0 else secondary_limit
            excerpt = body[:limit].strip()
            snippet = f"[{src_name}] {art.title}\n{excerpt}" if excerpt else f"[{src_name}] {art.title}"
            remaining = total_limit - total_chars
            if remaining <= 40:
                break
            if len(snippet) > remaining:
                snippet = snippet[: remaining - 1].rstrip() + "…"
            parts.append(snippet)
            total_chars += len(snippet)

        # Select best cover image by image priority
        def _image_rank(art: StoredArticle) -> tuple[int, int]:
            spec = get_source(art.source_key, source_map)
            prio = spec.image_priority if spec else 0
            return (1 if art.cover_image_url else 0, prio)

        ranked_for_img = sorted(cluster_articles, key=_image_rank, reverse=True)
        best_image = next((a.cover_image_url for a in ranked_for_img if a.cover_image_url), None)

        # Deduplicated authoritative source links
        seen_urls: set[str] = set()
        sources: list[BriefingSource] = []
        for art in ranked_for_body:
            if art.canonical_url and art.canonical_url not in seen_urls:
                seen_urls.add(art.canonical_url)
                sources.append(
                    BriefingSource(
                        name=get_source_name(art.source_key, source_map),
                        url=art.canonical_url,
                    )
                )

        fused.append(
            FusedCluster(
                cluster_id=cid,
                topic=raw_cluster.topic.strip(),
                category=raw_cluster.category.strip() or "AI 与半导体行业",
                score=raw_cluster.score,
                article_ids=[a.id for a in ranked_for_body],
                primary_source=get_source_name(ranked_for_body[0].source_key, source_map),
                published_ts=max(a.published_ts for a in cluster_articles),
                fused_text="\n\n".join(parts),
                cover_image=best_image,
                sources=sources,
            )
        )

    return fused


def hydrate_briefing_document(
    raw_doc: BriefingDocument,
    fused_clusters: list[FusedCluster],
    *,
    edition_date: str,
    headline_count: int,
    brief_count: int,
    triage_model: str,
    editor_model: str,
) -> tuple[BriefingDocument, list[int]]:
    """Validate cluster references, enforce A/B caps, and hydrate authoritative URLs & images."""
    fused_by_id = {c.cluster_id: c for c in fused_clusters}
    used_cluster_ids: set[int] = set()
    selected_article_ids: list[int] = []

    clean_headlines: list[HeadlineItem] = []
    for item in raw_doc.headlines:
        if len(clean_headlines) >= headline_count:
            break
        cluster = fused_by_id.get(item.cluster_id)
        if cluster is None or item.cluster_id in used_cluster_ids:
            continue
        used_cluster_ids.add(item.cluster_id)
        selected_article_ids.extend(cluster.article_ids)
        clean_headlines.append(
            HeadlineItem(
                cluster_id=item.cluster_id,
                category=item.category.strip() or cluster.category,
                title=item.title.strip(),
                summary=item.summary.strip(),
                key_specs=[s.strip() for s in item.key_specs if s and s.strip()][:5],
                cover_image=cluster.cover_image,
                sources=cluster.sources,
            )
        )

    clean_briefs: list[BriefItem] = []
    for item in raw_doc.briefs:
        if len(clean_briefs) >= brief_count:
            break
        cluster = fused_by_id.get(item.cluster_id)
        if cluster is None or item.cluster_id in used_cluster_ids:
            continue
        used_cluster_ids.add(item.cluster_id)
        selected_article_ids.extend(cluster.article_ids)
        clean_briefs.append(
            BriefItem(
                cluster_id=item.cluster_id,
                category=item.category.strip() or cluster.category,
                title=item.title.strip(),
                summary=item.summary.strip(),
                sources=cluster.sources,
            )
        )

    hydrated = BriefingDocument(
        edition_date=edition_date,
        overview=raw_doc.overview.strip(),
        headlines=clean_headlines,
        briefs=clean_briefs,
        triage_model=triage_model,
        editor_model=editor_model,
    )
    return hydrated, sorted(set(selected_article_ids))


class NewswirePipeline:
    """Coordinates fetching, rule filtering, two-model LLM curation, and idempotent delivery."""

    def __init__(
        self,
        storage: NewswireStorage,
        fetcher: FeedFetcher | None = None,
    ) -> None:
        self.storage = storage
        self.fetcher = fetcher or FeedFetcher()

    async def poll_all(
        self,
        config: NewswireConfig,
        *,
        now_ts: int | None = None,
    ) -> list[SourcePollResult]:
        ts = int(now_ts if now_ts is not None else time.time())
        states = await self.storage.list_source_states()
        outcomes = await self.fetcher.fetch_all(config, states=states, fetched_ts=ts)

        results: list[SourcePollResult] = []
        for out in outcomes:
            if not out.ok:
                await self.storage.record_source_poll(
                    out.source.key,
                    ok=False,
                    poll_ts=ts,
                    status_code=out.status_code,
                    error=out.error,
                )
                results.append(
                    SourcePollResult(
                        source_key=out.source.key,
                        source_name=out.source.name,
                        ok=False,
                        status_code=out.status_code,
                        elapsed_ms=out.elapsed_ms,
                        used_proxy=out.used_proxy,
                        error=out.error,
                    )
                )
                continue

            if out.not_modified:
                await self.storage.record_source_poll(
                    out.source.key,
                    ok=True,
                    poll_ts=ts,
                    status_code=304,
                    etag=out.etag,
                    last_modified=out.last_modified,
                    entry_count=0,
                )
                results.append(
                    SourcePollResult(
                        source_key=out.source.key,
                        source_name=out.source.name,
                        ok=True,
                        status_code=304,
                        not_modified=True,
                        elapsed_ms=out.elapsed_ms,
                        used_proxy=out.used_proxy,
                    )
                )
                continue

            raw_articles = out.articles or []
            evaluated = [(art, *evaluate_article(art)) for art in raw_articles]
            inserted, passed, filtered = await self.storage.upsert_articles(evaluated)
            await self.storage.record_source_poll(
                out.source.key,
                ok=True,
                poll_ts=ts,
                status_code=out.status_code,
                etag=out.etag,
                last_modified=out.last_modified,
                entry_count=len(raw_articles),
            )
            results.append(
                SourcePollResult(
                    source_key=out.source.key,
                    source_name=out.source.name,
                    ok=True,
                    status_code=out.status_code,
                    fetched_count=len(raw_articles),
                    inserted_count=inserted,
                    passed_count=passed,
                    filtered_count=filtered,
                    elapsed_ms=out.elapsed_ms,
                    used_proxy=out.used_proxy,
                )
            )
        return results

    async def _call_structured_json(
        self,
        llm: LLMCaller,
        *,
        provider_ids: Sequence[str | None],
        system_prompt: str,
        prompt: str,
        schema_cls: type[_ModelT],
        stage_label: str,
    ) -> tuple[_ModelT, str | None]:
        candidates_to_try: list[str | None] = list(provider_ids) or [None]
        failures: list[tuple[str, Exception]] = []

        for idx, provider_id in enumerate(candidates_to_try):
            provider_label = provider_id or "default"
            last_validation_error = ""
            current_prompt = prompt
            stage_exc: Exception | None = None

            for attempt in range(2):
                try:
                    raw_output = await llm.generate(
                        provider_id=provider_id,
                        system_prompt=system_prompt,
                        prompt=current_prompt,
                    )
                except Exception as exc:
                    stage_exc = exc
                    break

                json_str = extract_json_object(raw_output)
                try:
                    return schema_cls.model_validate_json(json_str), provider_id
                except (ValidationError, ValueError) as exc:
                    last_validation_error = str(exc)
                    logger.warning(
                        "[newswire] %s 模型 %s JSON validation failed (attempt %d/2): %s",
                        stage_label,
                        provider_label,
                        attempt + 1,
                        last_validation_error[:300],
                    )
                    current_prompt = (
                        f"{prompt}\n\n"
                        f"【重要修正】你上一次的输出未能通过 JSON 校验，错误如下：\n{last_validation_error[:600]}\n"
                        "请严格仅输出符合 Schema 的纯 JSON 对象，不要包含 Markdown 解释文字。"
                    )

            if stage_exc is None:
                stage_exc = ValueError(
                    f"{stage_label} 输出未能通过 JSON 校验: {last_validation_error[:400]}"
                )
            failures.append((provider_label, stage_exc))

            if idx + 1 < len(candidates_to_try):
                next_label = candidates_to_try[idx + 1] or "default"
                logger.warning(
                    "[newswire] %s 模型 %s 调用失败 (%s)，自动回退至 %s (%d/%d)",
                    stage_label,
                    provider_label,
                    str(stage_exc)[:300],
                    next_label,
                    idx + 2,
                    len(candidates_to_try),
                )

        if len(failures) == 1:
            raise failures[0][1]

        details = " | ".join(
            f"[{i}] {label}: {str(exc)[:220]}"
            for i, (label, exc) in enumerate(failures, 1)
        )
        raise RuntimeError(
            f"{stage_label} 全部候选模型均调用失败（共 {len(failures)} 个）：{details}"
        )

    async def build_briefing(
        self,
        config: NewswireConfig,
        llm: LLMCaller,
        *,
        force: bool = False,
        fallback_provider_id: str | None = None,
        poll_first: bool = True,
        now_ts: int | None = None,
    ) -> tuple[BriefingRecord | None, list[SourcePollResult], str | None]:
        """Run the full briefing generation pipeline.

        Returns (briefing_record, poll_results, notice_or_empty_reason).
        """
        ts = int(now_ts if now_ts is not None else time.time())
        edition_date = datetime.fromtimestamp(ts, tz=config.tzinfo).strftime("%Y-%m-%d")
        poll_results: list[SourcePollResult] = []

        if not force:
            cached = await self.storage.get_latest_briefing(edition_date)
            if cached is not None:
                return cached, poll_results, None

        if poll_first:
            poll_results = await self.poll_all(config, now_ts=ts)
            await self.storage.prune_old_data(retention_days=30, now_ts=ts)

        since_ts = ts - config.lookback_hours * 3600
        exclude_briefed_since_ts = ts - 72 * 3600
        total_recent, passed_recent, _ = await self.storage.count_recent_articles(since_ts)

        active_source_map = config.active_source_map()
        if not active_source_map:
            return (
                None,
                poll_results,
                "尚未配置任何 RSS 订阅源，请在插件 WebUI 的「RSS 订阅源列表」中添加。",
            )

        candidates = await self.storage.get_candidate_articles(
            since_ts=since_ts,
            exclude_briefed_since_ts=exclude_briefed_since_ts,
            limit=config.max_total_items_for_llm,
            enabled_sources=list(active_source_map.keys()),
            allow_edition_date=edition_date if force else None,
        )
        if not candidates:
            return (
                None,
                poll_results,
                f"过去 {config.lookback_hours} 小时内暂无未播报的合格新闻（扫描 {total_recent} 条，规则过检 {passed_recent} 条）。",
            )

        triage_providers, editor_providers = config.resolve_provider_chains(fallback_provider_id)
        target_candidates = config.candidate_target_count
        recent_briefings = await self.storage.list_recent_briefings(
            since_ts=exclude_briefed_since_ts,
            exclude_edition_date=edition_date,
        )

        # Stage 3A: 初筛模型 (Pass A)
        triage_sys, triage_user = build_triage_prompts(
            candidates,
            target_candidates=target_candidates,
            source_map=active_source_map,
            briefing_title=config.briefing_title,
            recent_briefings=recent_briefings,
        )
        triage_result, used_triage_provider = await self._call_structured_json(
            llm,
            provider_ids=triage_providers,
            system_prompt=triage_sys,
            prompt=triage_user,
            schema_cls=TriageResult,
            stage_label="初筛模型 (Pass A)",
        )

        articles_by_id = {a.id: a for a in candidates}
        fused_clusters = fuse_clusters(
            triage_result,
            articles_by_id,
            high_budget_count=config.total_briefing_items + 2,
            max_clusters=target_candidates,
            source_map=active_source_map,
        )
        if not fused_clusters:
            return (
                None,
                poll_results,
                f"初筛模型过滤后暂无可入选的事件簇（扫描 {total_recent} 条，过检 {passed_recent} 条）。",
            )

        # Stage 3B: 主编模型 (Pass B)
        editor_sys, editor_user = build_editor_prompts(
            fused_clusters,
            edition_date=edition_date,
            headline_count=config.headline_count,
            brief_count=config.brief_count,
            briefing_title=config.briefing_title,
            recent_briefings=recent_briefings,
        )
        raw_doc, used_editor_provider = await self._call_structured_json(
            llm,
            provider_ids=editor_providers,
            system_prompt=editor_sys,
            prompt=editor_user,
            schema_cls=BriefingDocument,
            stage_label="主编模型 (Pass B)",
        )

        hydrated_doc, selected_article_ids = hydrate_briefing_document(
            raw_doc,
            fused_clusters,
            edition_date=edition_date,
            headline_count=config.headline_count,
            brief_count=config.brief_count,
            triage_model=used_triage_provider or "default",
            editor_model=used_editor_provider or "default",
        )
        if not hydrated_doc.headlines and not hydrated_doc.briefs:
            return (
                None,
                poll_results,
                "主编模型未从候选池选出有效新闻条目，本次不发布简报。",
            )

        record = await self.storage.save_briefing(
            edition_date=edition_date,
            created_ts=ts,
            status="ready",
            scanned_count=total_recent,
            passed_count=passed_recent,
            document=hydrated_doc,
            briefed_article_ids=selected_article_ids,
        )
        return record, poll_results, None

    async def deliver_briefing(
        self,
        briefing: BriefingRecord,
        targets: list[str],
        sender: MessageSender,
        rendered_text: str,
        *,
        force: bool = False,
        now_ts: int | None = None,
    ) -> DeliverySummary:
        """Broadcast a briefing to target sessions with SQLite-backed idempotency."""
        ts = int(now_ts if now_ts is not None else time.time())
        summary = DeliverySummary(briefing_id=briefing.id, total_targets=len(targets))

        for umo in targets:
            if not force and await self.storage.has_delivered(briefing.id, umo):
                summary.skipped += 1
                continue
            try:
                ok = await sender(umo, rendered_text)
                if ok:
                    await self.storage.record_delivery(
                        briefing_id=briefing.id,
                        umo=umo,
                        delivered_ts=ts,
                        status="sent",
                    )
                    summary.sent += 1
                else:
                    err = "send_message returned False"
                    await self.storage.record_delivery(
                        briefing_id=briefing.id,
                        umo=umo,
                        delivered_ts=ts,
                        status="failed",
                        error=err,
                    )
                    summary.failed += 1
                    summary.errors[umo] = err
            except Exception as exc:
                err = f"{type(exc).__name__}: {exc}"
                await self.storage.record_delivery(
                    briefing_id=briefing.id,
                    umo=umo,
                    delivered_ts=ts,
                    status="failed",
                    error=err,
                )
                summary.failed += 1
                summary.errors[umo] = err

        return summary
