"""Unit tests for SQLite persistence, 72h cross-day dedup, and delivery idempotency."""

from __future__ import annotations

from pathlib import Path

import pytest

from newswire.models import BriefingDocument, HeadlineItem, RawArticle
from newswire.storage import NewswireStorage


def _make_article(idx: int, *, published_ts: int, source_key: str = "techpowerup") -> RawArticle:
    return RawArticle(
        source_key=source_key,
        dedup_key=f"{source_key}:guid-{idx}",
        canonical_url=f"https://example.com/news/{idx}",
        title=f"Hardware News #{idx}",
        published_ts=published_ts,
        fetched_ts=published_ts,
        tags=["GPUs"],
        summary_text=f"Summary {idx}",
        content_text=f"Content {idx}",
    )


@pytest.mark.asyncio
async def test_storage_upsert_dedup_and_source_state(tmp_path: Path) -> None:
    storage = NewswireStorage(tmp_path / "newswire.db")
    await storage.initialize()
    try:
        now = 1_800_000_000
        batch = [
            (_make_article(1, published_ts=now - 100), "passed_rule", None),
            (_make_article(2, published_ts=now - 200), "filtered_rule", "promo"),
        ]
        ins, passed, filt = await storage.upsert_articles(batch)
        assert (ins, passed, filt) == (2, 1, 1)

        # Re-inserting same dedup_keys must be ignored idempotently
        ins2, passed2, filt2 = await storage.upsert_articles(batch)
        assert (ins2, passed2, filt2) == (0, 0, 0)

        assert await storage.count_recent_articles(now - 3600) == (2, 1, 1)

        await storage.record_source_poll(
            "wccftech",
            ok=False,
            poll_ts=now,
            status_code=403,
            error="Cloudflare challenge",
        )
        st = await storage.get_source_state("wccftech")
        assert st is not None
        assert st.consecutive_failures == 1
        assert st.last_error == "Cloudflare challenge"

        await storage.record_source_poll(
            "wccftech",
            ok=True,
            poll_ts=now + 60,
            status_code=200,
            etag='"abc"',
            entry_count=20,
        )
        st2 = await storage.get_source_state("wccftech")
        assert st2 is not None
        assert st2.consecutive_failures == 0
        assert st2.etag == '"abc"'
        assert st2.last_entry_count == 20
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_storage_72h_cross_day_dedup_and_deliveries(tmp_path: Path) -> None:
    storage = NewswireStorage(tmp_path / "newswire.db")
    await storage.initialize()
    try:
        now = 1_800_000_000
        a1 = _make_article(1, published_ts=now - 300)
        a2 = _make_article(2, published_ts=now - 200)
        await storage.upsert_articles([(a1, "passed_rule", None), (a2, "passed_rule", None)])

        cands = await storage.get_candidate_articles(
            since_ts=now - 86400,
            exclude_briefed_since_ts=now - 72 * 3600,
            limit=50,
        )
        assert len(cands) == 2

        doc = BriefingDocument(
            edition_date="2026-11-27",
            overview="今日显卡与存储双线齐发。",
            headlines=[
                HeadlineItem(
                    cluster_id=1,
                    category="GPU / 显卡",
                    title="测试头条",
                    summary="测试摘要",
                )
            ],
        )
        rec = await storage.save_briefing(
            edition_date="2026-11-27",
            created_ts=now,
            status="ready",
            scanned_count=2,
            passed_count=2,
            document=doc,
            briefed_article_ids=[cands[0].id],
        )
        assert rec.id >= 1

        # cands[0] must now be excluded from future candidate queries
        remaining = await storage.get_candidate_articles(
            since_ts=now - 86400,
            exclude_briefed_since_ts=now - 72 * 3600,
            limit=50,
        )
        assert [a.id for a in remaining] == [cands[1].id]

        # Same-day force rerun with allow_edition_date='2026-11-27' can reuse today's briefed article
        rerun_cands = await storage.get_candidate_articles(
            since_ts=now - 86400,
            exclude_briefed_since_ts=now - 72 * 3600,
            limit=50,
            allow_edition_date="2026-11-27",
        )
        assert {a.id for a in rerun_cands} == {cands[0].id, cands[1].id}

        # Next-day force rerun ('2026-11-28') must STILL exclude yesterday's briefed article
        next_day_cands = await storage.get_candidate_articles(
            since_ts=now - 86400,
            exclude_briefed_since_ts=now - 72 * 3600,
            limit=50,
            allow_edition_date="2026-11-28",
        )
        assert [a.id for a in next_day_cands] == [cands[1].id]

        # Delivery idempotency
        assert await storage.has_delivered(rec.id, "qq:group:100") is False
        await storage.record_delivery(
            briefing_id=rec.id,
            umo="qq:group:100",
            delivered_ts=now,
            status="sent",
        )
        assert await storage.has_delivered(rec.id, "qq:group:100") is True

        # Pruning old data (>30 days)
        deleted = await storage.prune_old_data(retention_days=30, now_ts=now + 31 * 86400)
        assert deleted == 2
        assert await storage.get_latest_briefing() is None
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_list_recent_briefings_returns_latest_per_prior_day(tmp_path: Path) -> None:
    storage = NewswireStorage(tmp_path / "recent.db")
    await storage.initialize()
    try:
        base_ts = 1_800_000_000

        def _doc(date_str: str, title: str) -> BriefingDocument:
            return BriefingDocument(
                edition_date=date_str,
                overview=f"{date_str} 主线",
                headlines=[
                    HeadlineItem(
                        cluster_id=1,
                        category="存储与内存",
                        title=title,
                        summary=f"{title} 详细说明",
                    )
                ],
            )

        # Older than 72h -> should be excluded by since_ts
        await storage.save_briefing(
            edition_date="2026-11-25",
            created_ts=base_ts - 96 * 3600,
            status="ready",
            scanned_count=10,
            passed_count=5,
            document=_doc("2026-11-25", "旧闻不应出现"),
            briefed_article_ids=[],
        )
        # 2 days ago
        await storage.save_briefing(
            edition_date="2026-11-28",
            created_ts=base_ts - 48 * 3600,
            status="ready",
            scanned_count=10,
            passed_count=5,
            document=_doc("2026-11-28", "前天新闻"),
            briefed_article_ids=[],
        )
        # Yesterday: two same-day reruns; only the latest should be returned
        await storage.save_briefing(
            edition_date="2026-11-29",
            created_ts=base_ts - 24 * 3600,
            status="ready",
            scanned_count=10,
            passed_count=5,
            document=_doc("2026-11-29", "昨天第一版"),
            briefed_article_ids=[],
        )
        await storage.save_briefing(
            edition_date="2026-11-29",
            created_ts=base_ts - 23 * 3600,
            status="ready",
            scanned_count=10,
            passed_count=5,
            document=_doc("2026-11-29", "TrendForce：内存价格预计2028年回落"),
            briefed_article_ids=[],
        )
        # Today -> excluded when exclude_edition_date='2026-11-30'
        await storage.save_briefing(
            edition_date="2026-11-30",
            created_ts=base_ts,
            status="ready",
            scanned_count=10,
            passed_count=5,
            document=_doc("2026-11-30", "今天第一版"),
            briefed_article_ids=[],
        )

        recent = await storage.list_recent_briefings(
            since_ts=base_ts - 72 * 3600,
            exclude_edition_date="2026-11-30",
        )
        assert [r.edition_date for r in recent] == ["2026-11-29", "2026-11-28"]
        assert recent[0].document.headlines[0].title == "TrendForce：内存价格预计2028年回落"
        assert recent[1].document.headlines[0].title == "前天新闻"
    finally:
        await storage.close()
