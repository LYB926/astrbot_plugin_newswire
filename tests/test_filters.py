"""Unit tests for per-source deterministic rule pre-filtering."""

from __future__ import annotations

from newswire.filters import evaluate_article
from newswire.models import RawArticle
from newswire.parser import parse_feed
from tests.fixtures.rss_samples import (
    GURU3D_XML,
    KITGURU_XML,
    TECHPOWERUP_XML,
    TOMSHARDWARE_XML,
    WCCFTECH_XML,
)


def _article(**overrides) -> RawArticle:
    base = {
        "source_key": "tomshardware",
        "dedup_key": "tomshardware:1",
        "canonical_url": "https://www.tomshardware.com/news/test",
        "title": "Sample Hardware News",
        "published_ts": 1_800_000_000,
        "fetched_ts": 1_800_000_000,
        "tags": [],
        "summary_text": "",
        "content_text": "",
    }
    base.update(overrides)
    return RawArticle(**base)


def test_tomshardware_filters_paid_deals_and_keeps_news() -> None:
    arts = parse_feed("tomshardware", TOMSHARDWARE_XML, fetched_ts=1_800_000_000)
    assert evaluate_article(arts[0]) == ("passed_rule", None)
    assert evaluate_article(arts[1]) == ("filtered_rule", "tomshardware:paid")
    assert evaluate_article(arts[2]) == ("filtered_rule", "tomshardware:deal_title")

    gift_guide = _article(tags=["Gift Guides and Seasonal Sales"])
    assert evaluate_article(gift_guide) == ("filtered_rule", "tomshardware:deal_tag")

    best_url = _article(canonical_url="https://www.tomshardware.com/best-picks/best-ssds")
    assert evaluate_article(best_url) == ("filtered_rule", "tomshardware:deal_url")

    view_deals = _article(content_text="Check this out View Deal and also View Deal now")
    assert evaluate_article(view_deals) == ("filtered_rule", "tomshardware:view_deal_affiliate")


def test_wccftech_filters_deals_and_pure_gaming_but_keeps_hardware() -> None:
    arts = parse_feed("wccftech", WCCFTECH_XML, fetched_ts=1_800_000_000)
    assert evaluate_article(arts[0]) == ("passed_rule", None)
    assert evaluate_article(arts[1]) == ("filtered_rule", "wccftech:non_hardware_gaming")
    assert evaluate_article(arts[2]) == ("filtered_rule", "wccftech:deals_tag")

    # Gaming tag + strong hardware keyword (e.g. DLSS 4 benchmark) should pass
    dlss_gaming = _article(
        source_key="wccftech",
        title="DLSS 4.5 Brings Multi-Frame Generation to RTX 5090",
        tags=["Gaming"],
    )
    assert evaluate_article(dlss_gaming) == ("passed_rule", None)


def test_kitguru_filters_pure_gaming_and_keeps_cooling() -> None:
    arts = parse_feed("kitguru", KITGURU_XML, fetched_ts=1_800_000_000)
    assert evaluate_article(arts[0]) == ("passed_rule", None)
    assert evaluate_article(arts[1]) == ("filtered_rule", "kitguru:pure_gaming")

    uk_deal = _article(
        source_key="kitguru",
        title="Corsair cuts £80 off DDR5 RAM kit",
        tags=["Memory"],
    )
    assert evaluate_article(uk_deal) == ("filtered_rule", "kitguru:deal_title")


def test_techpowerup_and_guru3d_rules() -> None:
    tpu = parse_feed("techpowerup", TECHPOWERUP_XML, fetched_ts=1_800_000_000)
    assert evaluate_article(tpu[0]) == ("passed_rule", None)
    assert evaluate_article(tpu[1]) == ("filtered_rule", "techpowerup:promo_title")

    guru = parse_feed("guru3d", GURU3D_XML, fetched_ts=1_800_000_000)
    assert evaluate_article(guru[0]) == ("passed_rule", None)
    assert evaluate_article(guru[1]) == ("passed_rule", None)


def test_custom_source_applies_gentle_universal_deal_and_paid_guards() -> None:
    custom_news = _article(
        source_key="custom:notebookcheck_12345678",
        title="Notebookcheck tests Zen 6 mobile APU efficiency",
    )
    assert evaluate_article(custom_news) == ("passed_rule", None)

    custom_deal = _article(
        source_key="custom:notebookcheck_12345678",
        title="Black Friday Deal: RTX 5070 drops to $499",
    )
    assert evaluate_article(custom_deal) == (
        "filtered_rule",
        "custom:notebookcheck_12345678:deal_title",
    )

    custom_paid = _article(
        source_key="custom:notebookcheck_12345678",
        title="Subscriber Exclusive Deep Dive",
        is_paid=True,
    )
    assert evaluate_article(custom_paid) == (
        "filtered_rule",
        "custom:notebookcheck_12345678:paid",
    )
