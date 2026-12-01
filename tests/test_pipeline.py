"""End-to-end tests for config, dual-client fetcher, two-model LLM pipeline, and formatter."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from newswire.config import NewswireConfig
from newswire.fetcher import FeedFetcher
from newswire.formatter import format_briefing_text, format_status_report
from newswire.pipeline import NewswirePipeline
from newswire.prompts import extract_json_object
from newswire.storage import NewswireStorage
from tests.fixtures.rss_samples import (
    GURU3D_XML,
    KITGURU_XML,
    TECHPOWERUP_XML,
    TOMSHARDWARE_XML,
    WCCFTECH_XML,
)

NOW_TS = int(datetime(2026, 11, 27, 8, 30, 0, tzinfo=UTC).timestamp())


def test_config_normalization_candidate_budget_and_provider_fallback() -> None:
    cfg = NewswireConfig.from_mapping(
        {
            "triage_provider_id": "deepseek/deepseek-v4-flash",
            "editor_provider_id": "weekly_gemini/gemini-3.8-flash",
            "headline_count": 4,
            "brief_count": 8,
            "candidate_pool_limit": 30,
            "daily_push_time": "8:05",
            "target_sessions": ["umo:1", "umo:1", " umo:2 "],
        }
    )
    assert cfg.daily_push_time == "08:05"
    assert cfg.target_sessions == ["umo:1", "umo:2"]
    assert cfg.candidate_target_count == 24  # min(2*(4+8), 30)
    assert cfg.resolve_providers("fallback") == (
        "deepseek/deepseek-v4-flash",
        "weekly_gemini/gemini-3.8-flash",
    )

    # Capped at candidate_pool_limit
    cfg_capped = NewswireConfig.from_mapping(
        {"headline_count": 8, "brief_count": 15, "candidate_pool_limit": 30}
    )
    assert cfg_capped.candidate_target_count == 30

    # Mutual fallback when only one model is configured
    cfg_one = NewswireConfig.from_mapping({"editor_provider_id": "gemini"})
    assert cfg_one.resolve_providers("default") == ("gemini", "gemini")
    assert cfg_one.resolve_provider_chains("default") == (["gemini"], ["gemini"])

    # Ordered provider lists deduplicate while preserving priority order
    cfg_lists = NewswireConfig.from_mapping(
        {
            "triage_provider_ids": ["ds-1", " ds-2 ", "ds-1", ""],
            "editor_provider_ids": ["gem-1", "ds-2"],
        }
    )
    assert cfg_lists.triage_provider_ids == ["ds-1", "ds-2"]
    assert cfg_lists.editor_provider_ids == ["gem-1", "ds-2"]
    assert cfg_lists.resolve_provider_chains("default") == (
        ["ds-1", "ds-2"],
        ["gem-1", "ds-2"],
    )

    # Empty Pass A list falls back to Pass B ordered list
    cfg_only_editor_list = NewswireConfig.from_mapping(
        {"editor_provider_ids": ["gem-1", "ds-2"]}
    )
    assert cfg_only_editor_list.resolve_provider_chains("default") == (
        ["gem-1", "ds-2"],
        ["gem-1", "ds-2"],
    )

    cfg_none = NewswireConfig.from_mapping({})
    assert cfg_none.resolve_providers("default") == ("default", "default")
    assert cfg_none.resolve_provider_chains("default") == (["default"], ["default"])


def test_custom_sources_parsing_proxy_and_empty_builtin_override() -> None:
    cfg = NewswireConfig.from_mapping(
        {
            "rss_sources": [
                "Notebookcheck|https://www.notebookcheck.net/RSS-Feed.xml",
                "VideoCardz|https://videocardz.com/rss-feed|proxy",
                "https://www.anandtech.com/rss/",
                "https://blocked.example.com/feed.xml｜代理",
                "not-a-valid-entry",
            ],
            "proxy_url": "http://127.0.0.1:7892",
        }
    )
    specs = cfg.active_source_specs()
    assert len(specs) == 4
    by_name = {s.name: s for s in specs}
    assert set(by_name.keys()) == {
        "Notebookcheck",
        "VideoCardz",
        "anandtech.com",
        "blocked.example.com",
    }
    assert cfg.should_use_proxy(by_name["Notebookcheck"].key) is False
    assert cfg.should_use_proxy(by_name["VideoCardz"].key) is True
    assert cfg.should_use_proxy(by_name["anandtech.com"].key) is False
    assert cfg.should_use_proxy(by_name["blocked.example.com"].key) is True
    assert set(cfg.proxied_domains()) == {"videocardz.com", "blocked.example.com"}

    # Deleting all preset sources leaves active_source_specs empty (no silent resurrection)
    cfg_empty = NewswireConfig.from_mapping({"rss_sources": []})
    assert cfg_empty.active_source_specs() == []

    # Built-in URLs inside rss_sources retain their canonical keys and fallback URLs
    cfg_default = NewswireConfig.from_mapping({"proxy_url": "http://127.0.0.1:7892"})
    assert cfg_default.active_source_keys() == [
        "techpowerup",
        "tomshardware",
        "wccftech",
        "kitguru",
        "guru3d",
    ]
    assert cfg_default.should_use_proxy("wccftech") is True
    assert cfg_default.should_use_proxy("techpowerup") is False

    # Legacy enabled_sources/proxied_sources/custom_sources still migrate cleanly
    cfg_legacy = NewswireConfig.from_mapping(
        {
            "enabled_sources": ["guru3d"],
            "custom_sources": ["CustomSite|https://custom.example.com/rss.xml|proxy"],
            "proxy_url": "http://127.0.0.1:7892",
        }
    )
    assert len(cfg_legacy.active_source_specs()) == 2
    assert cfg_legacy.active_source_specs()[0].key == "guru3d"
    assert cfg_legacy.should_use_proxy(cfg_legacy.active_source_specs()[1].key) is True


def test_extract_json_object_handles_think_tags_and_markdown_fences() -> None:
    raw = '<think>reasoning {not json}</think>\n```json\n{"clusters": [], "dropped_article_ids": []}\n```'
    assert json.loads(extract_json_object(raw)) == {"clusters": [], "dropped_article_ids": []}


def _make_mock_fetcher() -> tuple[FeedFetcher, list[str], list[str]]:
    direct_hits: list[str] = []
    proxy_hits: list[str] = []

    def direct_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        direct_hits.append(url)
        if "techpowerup.com" in url:
            return httpx.Response(200, text=TECHPOWERUP_XML, headers={"ETag": '"tpu-1"'})
        if "tomshardware.com" in url:
            return httpx.Response(200, text=TOMSHARDWARE_XML)
        if "kitguru.net" in url:
            return httpx.Response(200, text=KITGURU_XML)
        if "guru3d.com" in url:
            return httpx.Response(200, text=GURU3D_XML)
        return httpx.Response(404)

    def proxy_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        proxy_hits.append(url)
        if "wccftech.com" in url:
            if request.headers.get("If-None-Match") == '"wccf-1"':
                return httpx.Response(304)
            return httpx.Response(200, text=WCCFTECH_XML, headers={"ETag": '"wccf-1"'})
        return httpx.Response(404)

    direct_client = httpx.AsyncClient(transport=httpx.MockTransport(direct_handler))
    proxy_client = httpx.AsyncClient(transport=httpx.MockTransport(proxy_handler))
    return FeedFetcher(direct_client=direct_client, proxy_client=proxy_client), direct_hits, proxy_hits


class _FakeDualModelLLM:
    """Simulates Pass A (初筛模型) + Pass B (主编模型) including 1-time JSON retry."""

    def __init__(self) -> None:
        self.calls: list[dict[str, str | None]] = []
        self._editor_attempts = 0

    async def generate(
        self,
        *,
        provider_id: str | None,
        system_prompt: str,
        prompt: str,
    ) -> str:
        self.calls.append(
            {
                "provider_id": provider_id,
                "system_prompt": system_prompt,
                "prompt": prompt,
            }
        )
        if "Pass A" in system_prompt:
            # Parse candidate cards embedded in user prompt so IDs match DB rows dynamically
            json_start = prompt.find("[")
            cards = json.loads(prompt[json_start:])
            by_title = {c["title"]: c["id"] for c in cards}

            rdna_ids = [
                aid
                for title, aid in by_title.items()
                if "RDNA 5" in title or "GFX13" in title
            ]
            rtx_ids = [aid for title, aid in by_title.items() if "RTX 5080" in title]
            noctua_ids = [aid for title, aid in by_title.items() if "Noctua" in title]
            kioxia_ids = [aid for title, aid in by_title.items() if "Kioxia" in title]

            raw_clusters = [
                {
                    "cluster_id": 1,
                    "topic": "AMD RDNA 5 GFX13 登陆 Linux 7.5 内核",
                    "category": "GPU / 显卡",
                    "score": 9,
                    "article_ids": rdna_ids,
                    "reason": "三家外媒同步报道 RDNA 5 早期驱动合并",
                },
                {
                    "cluster_id": 2,
                    "topic": "RTX 5080 SUPER 24GB 曝光",
                    "category": "GPU / 显卡",
                    "score": 8,
                    "article_ids": rtx_ids,
                    "reason": "单颗 3GB GDDR7 带来 24GB 显存",
                },
                {
                    "cluster_id": 3,
                    "topic": "Noctua NH-D15 G2 黑化版发布",
                    "category": "主板与装机",
                    "score": 7,
                    "article_ids": noctua_ids,
                    "reason": "旗舰双塔风冷新品定价 159.9 美元",
                },
                {
                    "cluster_id": 4,
                    "topic": "铠侠 PCIe 5.0 Exceria Pro G2 固态发布",
                    "category": "存储与内存",
                    "score": 7,
                    "article_ids": kioxia_ids,
                    "reason": "14500 MB/s 顺序读取",
                },
            ]
            return json.dumps(
                {
                    "clusters": [c for c in raw_clusters if c["article_ids"]],
                    "dropped_article_ids": [],
                },
                ensure_ascii=False,
            )

        # Pass B (主编模型): fail once with malformed JSON to verify auto-retry!
        self._editor_attempts += 1
        if self._editor_attempts == 1:
            return "not valid json at all"

        return json.dumps(
            {
                "edition_date": "2026-11-27",
                "overview": "AMD RDNA 5 现身 Linux 7.5，RTX 5080 SUPER 与高速 PCIe 5.0 SSD 同步更新。",
                "headlines": [
                    {
                        "cluster_id": 1,
                        "category": "GPU / 显卡",
                        "title": "AMD RDNA 5 (GFX13) 补丁登陆 Linux 7.5 内核",
                        "summary": "AMD 已将下一代 RDNA 5（GFX13）显示与计算模块补丁合入 Linux 7.5，曝光 32 Gbps GDDR7 显存控制器与重构光追单元。",
                        "key_specs": ["RDNA 5", "GFX13", "32 Gbps GDDR7"],
                        # Deliberately fake source URL to prove hydration overwrites it
                        "sources": [{"name": "Fake", "url": "https://fake.invalid"}],
                    },
                    {
                        "cluster_id": 999,  # Hallucinated cluster_id should be dropped!
                        "category": "CPU / 芯片",
                        "title": "幻觉新闻",
                        "summary": "应被过滤",
                    },
                ],
                "briefs": [
                    {
                        "cluster_id": 2,
                        "category": "GPU / 显卡",
                        "title": "RTX 5080 SUPER 24GB 进入验证阶段",
                        "summary": "采用 GB203-450 与单颗 3GB GDDR7 显存颗粒，整卡功耗或达 400W。",
                    },
                    {
                        "cluster_id": 4,
                        "category": "存储与内存",
                        "title": "铠侠发布 Exceria Pro G2 PCIe 5.0 固态",
                        "summary": "搭载 218 层 BiCS8 闪存，顺序读取高达 14,500 MB/s，提供 1TB/2TB/4TB。",
                    },
                ],
            },
            ensure_ascii=False,
        )


@pytest.mark.asyncio
async def test_full_pipeline_dual_model_proxy_isolation_and_hydration(tmp_path: Path) -> None:
    storage = NewswireStorage(tmp_path / "newswire.db")
    await storage.initialize()
    fetcher, direct_hits, proxy_hits = _make_mock_fetcher()
    pipeline = NewswirePipeline(storage, fetcher=fetcher)
    llm = _FakeDualModelLLM()

    cfg = NewswireConfig.from_mapping(
        {
            "triage_provider_id": "deepseek/deepseek-v4-flash",
            "editor_provider_id": "weekly_gemini/gemini-3.8-flash",
            "proxy_url": "http://127.0.0.1:7892",
            "proxied_sources": ["wccftech"],
            "headline_count": 2,
            "brief_count": 3,
            "candidate_pool_limit": 30,
        }
    )

    try:
        record, poll_results, notice = await pipeline.build_briefing(
            cfg,
            llm,
            force=False,
            poll_first=True,
            now_ts=NOW_TS,
        )
        assert notice is None
        assert record is not None
        assert len(poll_results) == 5

        # Proxy isolation: only Wccftech went through proxy_client!
        assert len(proxy_hits) == 1 and "wccftech.com" in proxy_hits[0]
        assert len(direct_hits) == 4
        assert all("wccftech.com" not in u for u in direct_hits)

        # Dual-model invocation check: 1 triage call + 2 editor calls (1 retry)
        assert len(llm.calls) == 3
        assert llm.calls[0]["provider_id"] == "deepseek/deepseek-v4-flash"
        assert llm.calls[1]["provider_id"] == "weekly_gemini/gemini-3.8-flash"
        assert llm.calls[2]["provider_id"] == "weekly_gemini/gemini-3.8-flash"

        # Ground-truth hydration checks
        doc = record.document
        assert len(doc.headlines) == 1  # Hallucinated cluster 999 dropped
        h1 = doc.headlines[0]
        # Tom's Hardware 1920px image wins for fused 3-source RDNA 5 cluster
        assert h1.cover_image == "https://cdn.mos.cms.futurecdn.net/rdna5-1920.jpg"
        source_names = [s.name for s in h1.sources]
        assert source_names[0] == "Tom's Hardware"
        assert set(source_names) == {"Tom's Hardware", "TechPowerUp", "Guru3D"}
        assert all("fake.invalid" not in s.url for s in h1.sources)

        assert len(doc.briefs) == 2
        assert doc.triage_model == "deepseek/deepseek-v4-flash"
        assert doc.editor_model == "weekly_gemini/gemini-3.8-flash"

        # Formatter output sanity
        text = format_briefing_text(record)
        assert "📰 RSS新闻专线 · 2026-11-27" in text
        assert "AMD RDNA 5 (GFX13)" in text
        assert "核心参数：RDNA 5 · GFX13 · 32 Gbps GDDR7" in text
        assert "Tom's Hardware https://www.tomshardware.com" in text

        # Second call on same day without force returns cached briefing with 0 extra LLM calls
        cached, poll2, _ = await pipeline.build_briefing(
            cfg,
            llm,
            force=False,
            poll_first=True,
            now_ts=NOW_TS + 120,
        )
        assert cached is not None and cached.id == record.id
        assert poll2 == []
        assert len(llm.calls) == 3

        # Re-polling Wccftech honors ETag -> 304 Not Modified
        re_poll = await pipeline.poll_all(cfg, now_ts=NOW_TS + 600)
        wccf_res = next(r for r in re_poll if r.source_key == "wccftech")
        assert wccf_res.ok is True
        assert wccf_res.not_modified is True

        # Idempotent delivery check
        sent_log: list[tuple[str, str]] = []

        async def fake_sender(umo: str, body: str) -> bool:
            sent_log.append((umo, body))
            return umo != "bad:umo"

        delivery1 = await pipeline.deliver_briefing(
            record,
            ["qq:group:1", "bad:umo"],
            fake_sender,
            text,
            force=False,
            now_ts=NOW_TS,
        )
        assert (delivery1.sent, delivery1.skipped, delivery1.failed) == (1, 0, 1)

        delivery2 = await pipeline.deliver_briefing(
            record,
            ["qq:group:1", "bad:umo"],
            fake_sender,
            text,
            force=False,
            now_ts=NOW_TS + 10,
        )
        assert (delivery2.sent, delivery2.skipped, delivery2.failed) == (0, 1, 1)

        # Same-day force rerun can reuse today's briefed articles and regenerate cleanly
        llm_calls_before = len(llm.calls)
        forced_record, _, forced_notice = await pipeline.build_briefing(
            cfg,
            llm,
            force=True,
            poll_first=False,
            now_ts=NOW_TS + 300,
        )
        assert forced_notice is None
        assert forced_record is not None
        assert forced_record.id > record.id
        assert len(forced_record.document.headlines) == 1
        assert len(llm.calls) == llm_calls_before + 2
        # Same-day force rerun must NOT inject today's own edition as "prior" dedup history
        assert "近 72 小时已播报往期简报条目" not in (llm.calls[-2]["prompt"] or "")

        # Next-day build injects prior day's briefing into BOTH Pass A and Pass B prompts
        from newswire.models import RawArticle

        next_day_ts = NOW_TS + 24 * 3600
        await storage.upsert_articles(
            [
                (
                    RawArticle(
                        source_key="tomshardware",
                        dedup_key="tomshardware:rdna5-followup",
                        canonical_url="https://www.tomshardware.com/news/rdna5-late-coverage",
                        title="AMD RDNA 5 GFX13 Spotted in Linux 7.5 Kernel",
                        published_ts=next_day_ts - 1800,
                        fetched_ts=next_day_ts - 1800,
                        tags=["GPUs"],
                        summary_text="Late follow-up coverage of the same RDNA 5 patch.",
                        content_text="Late follow-up coverage of the same RDNA 5 patch.",
                    ),
                    "passed_rule",
                    None,
                )
            ]
        )
        next_day_record, _, next_day_notice = await pipeline.build_briefing(
            cfg,
            llm,
            force=False,
            poll_first=False,
            now_ts=next_day_ts,
        )
        assert next_day_notice is None
        assert next_day_record is not None
        triage_call = llm.calls[-2]
        editor_call = llm.calls[-1]
        assert "跨日语义去重" in (triage_call["system_prompt"] or "")
        assert "AMD RDNA 5 (GFX13) 补丁登陆 Linux 7.5 内核" in (triage_call["prompt"] or "")
        assert "近 72 小时已播报往期简报" in (editor_call["system_prompt"] or "")
        assert "AMD RDNA 5 (GFX13) 补丁登陆 Linux 7.5 内核" in (editor_call["prompt"] or "")
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_custom_rss_source_end_to_end_poll_status_and_fusion(tmp_path: Path) -> None:
    custom_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel>
      <title>Notebookcheck</title>
      <item>
        <title>AMD Zen 6 Mobile APU Leaks With 16 Cores</title>
        <link>https://www.notebookcheck.net/zen6-mobile-leak.html</link>
        <guid>nbc-zen6-1</guid>
        <pubDate>Fri, 27 Nov 2026 07:00:00 +0000</pubDate>
        <description>Early benchmark reveals 16-core Zen 6 mobile chip with RDNA 5 iGPU.</description>
      </item>
    </channel></rss>
    """
    direct_hits: list[str] = []
    proxy_hits: list[str] = []

    def direct_handler(request: httpx.Request) -> httpx.Response:
        direct_hits.append(str(request.url))
        return httpx.Response(200, text=custom_xml)

    def proxy_handler(request: httpx.Request) -> httpx.Response:
        proxy_hits.append(str(request.url))
        return httpx.Response(200, text=custom_xml)

    storage = NewswireStorage(tmp_path / "custom.db")
    await storage.initialize()
    fetcher = FeedFetcher(
        direct_client=httpx.AsyncClient(transport=httpx.MockTransport(direct_handler)),
        proxy_client=httpx.AsyncClient(transport=httpx.MockTransport(proxy_handler)),
    )
    pipeline = NewswirePipeline(storage, fetcher=fetcher)
    cfg = NewswireConfig.from_mapping(
        {
            "rss_sources": [
                "Notebookcheck|https://www.notebookcheck.net/rss.xml",
                "ProxyFeed|https://blocked.example.com/rss.xml|proxy",
            ],
            "proxy_url": "http://127.0.0.1:7892",
        }
    )

    try:
        results = await pipeline.poll_all(cfg, now_ts=NOW_TS)
        assert len(results) == 2
        assert all(r.ok and r.inserted_count == 1 for r in results)
        assert direct_hits == ["https://www.notebookcheck.net/rss.xml"]
        assert proxy_hits == ["https://blocked.example.com/rss.xml"]

        states = await storage.list_source_states()
        status_text = format_status_report(
            cfg,
            states,
            recent_counts=(2, 2, 0),
            latest_briefing=None,
            next_poll_dt=None,
            next_push_dt=None,
        )
        assert "Notebookcheck: ✅ HTTP 200" in status_text
        assert "ProxyFeed [代理]: ✅ HTTP 200" in status_text
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_pipeline_provider_fallback_on_api_error_and_json_failure(tmp_path: Path) -> None:
    storage = NewswireStorage(tmp_path / "fallback.db")
    await storage.initialize()
    fetcher, _, _ = _make_mock_fetcher()
    pipeline = NewswirePipeline(storage, fetcher=fetcher)

    class _FallbackLLM:
        def __init__(self) -> None:
            self.calls: list[str | None] = []

        async def generate(
            self,
            *,
            provider_id: str | None,
            system_prompt: str,
            prompt: str,
        ) -> str:
            self.calls.append(provider_id)
            if "初筛编辑" in system_prompt:
                if provider_id == "triage-1":
                    raise RuntimeError("Error code: 429 - rate limit exceeded")
                if provider_id == "triage-2":
                    m_cards = prompt.split("候选事件簇：\n", 1)[1]
                    cards = json.loads(m_cards)
                    first_id = cards[0]["id"]
                    return json.dumps(
                        {
                            "clusters": [
                                {
                                    "cluster_id": 1,
                                    "topic": "RDNA 5",
                                    "category": "GPU / 显卡",
                                    "score": 9,
                                    "article_ids": [first_id],
                                    "reason": "重点硬件更新",
                                }
                            ],
                            "dropped_article_ids": [c["id"] for c in cards[1:]],
                        },
                        ensure_ascii=False,
                    )

            # Pass B: editor-1 triggers sensitive word 500 -> immediate fallback;
            # editor-2 returns invalid JSON twice -> fallback after 2 validation attempts;
            # editor-3 succeeds.
            if provider_id == "editor-1":
                raise RuntimeError(
                    "Error code: 500 - {'error': {'message': 'user sensitive words detected: jailbroken'}}"
                )
            if provider_id == "editor-2":
                return "not valid json at all"
            if provider_id == "editor-3":
                return json.dumps(
                    {
                        "edition_date": "2026-11-27",
                        "overview": "回退模型成功生成今日硬件简报。",
                        "headlines": [
                            {
                                "cluster_id": 1,
                                "category": "GPU / 显卡",
                                "title": "AMD RDNA 5 新进展",
                                "summary": "备用主编模型完成撰稿。",
                                "key_specs": ["RDNA 5"],
                            }
                        ],
                        "briefs": [],
                    },
                    ensure_ascii=False,
                )
            raise AssertionError(f"Unexpected provider_id: {provider_id}")

    cfg = NewswireConfig.from_mapping(
        {
            "triage_provider_ids": ["triage-1", "triage-2"],
            "editor_provider_ids": ["editor-1", "editor-2", "editor-3"],
            "proxy_url": "http://127.0.0.1:7892",
        }
    )
    llm = _FallbackLLM()
    try:
        record, _, notice = await pipeline.build_briefing(
            cfg,
            llm,
            force=False,
            poll_first=True,
            now_ts=NOW_TS,
        )
        assert notice is None
        assert record is not None
        # triage-1 (1 API fail) -> triage-2 (ok)
        # editor-1 (1 API fail) -> editor-2 (2 JSON fails) -> editor-3 (ok)
        assert llm.calls == [
            "triage-1",
            "triage-2",
            "editor-1",
            "editor-2",
            "editor-2",
            "editor-3",
        ]
        assert record.document.triage_model == "triage-2"
        assert record.document.editor_model == "editor-3"

        # Status report prints ordered chains with arrows
        status_text = format_status_report(
            cfg,
            await storage.list_source_states(),
            recent_counts=(5, 5, 0),
            latest_briefing=record,
            next_poll_dt=None,
            next_push_dt=None,
        )
        assert "初筛=triage-1 → triage-2" in status_text
        assert "主编=editor-1 → editor-2 → editor-3" in status_text

        # When all candidate providers in a stage fail, raise aggregated RuntimeError
        class _AlwaysFailLLM:
            async def generate(
                self,
                *,
                provider_id: str | None,
                system_prompt: str,
                prompt: str,
            ) -> str:
                raise RuntimeError(f"boom from {provider_id}")

        with pytest.raises(RuntimeError) as exc_info:
            await pipeline.build_briefing(
                cfg,
                _AlwaysFailLLM(),
                force=True,
                poll_first=False,
                now_ts=NOW_TS,
            )
        err_text = str(exc_info.value)
        assert "全部候选模型均调用失败" in err_text
        assert "triage-1" in err_text
        assert "triage-2" in err_text
    finally:
        await storage.close()
