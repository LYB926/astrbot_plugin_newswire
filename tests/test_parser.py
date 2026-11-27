"""Unit tests for lxml-based RSS/Atom parser covering all 5 source quirks."""

from __future__ import annotations

from datetime import UTC, datetime

from newswire.parser import normalize_url, parse_datetime_to_utc_ts, parse_feed
from tests.fixtures.rss_samples import (
    GURU3D_XML,
    KITGURU_XML,
    TECHPOWERUP_XML,
    TOMSHARDWARE_XML,
    WCCFTECH_XML,
)


def test_normalize_url_strips_tracking_and_trailing_slash() -> None:
    url = "HTTPS://WWW.TechPowerUp.com/330001/amd-rdna-5/?utm_source=rss&ref=home&id=7#top"
    assert normalize_url(url) == "https://www.techpowerup.com/330001/amd-rdna-5?id=7"


def test_parse_datetime_supports_rfc2822_and_iso8601() -> None:
    expected = int(datetime(2026, 11, 27, 5, 30, 0, tzinfo=UTC).timestamp())
    assert parse_datetime_to_utc_ts("Fri, 27 Nov 2026 05:30:00 +0000", 0) == expected
    assert parse_datetime_to_utc_ts("2026-11-27T05:30:00+00:00", 0) == expected
    assert parse_datetime_to_utc_ts("2026-11-27T05:30:00Z", 0) == expected
    assert parse_datetime_to_utc_ts("not-a-date", 12345) == 12345


def test_techpowerup_prefers_enclosure_over_thumbnail() -> None:
    articles = parse_feed("techpowerup", TECHPOWERUP_XML, fetched_ts=1_800_000_000)
    assert len(articles) == 2
    first = articles[0]
    assert first.cover_image_url == "https://www.techpowerup.com/img/rdna5_full.jpg"
    assert first.canonical_url == "https://www.techpowerup.com/330001/amd-rdna-5-gfx13-linux-7-5"
    assert first.dedup_key == "techpowerup:https://www.techpowerup.com/330001/"
    assert "PCIe Gen 5" in first.summary_text


def test_tomshardware_excludes_author_bio_and_trims_footer() -> None:
    articles = parse_feed("tomshardware", TOMSHARDWARE_XML, fetched_ts=1_800_000_000)
    assert len(articles) == 3

    first = articles[0]
    assert first.is_paid is False
    assert first.is_sponsored is False
    assert first.cover_image_url == "https://cdn.mos.cms.futurecdn.net/rdna5-1920.jpg"
    assert "veteran hardware journalist" not in first.content_text
    assert "Follow Tom's Hardware on Google News" not in first.content_text
    assert "32 Gbps GDDR7" in first.content_text

    paid = articles[1]
    assert paid.is_paid is True


def test_wccftech_extracts_tags_and_media_content() -> None:
    articles = parse_feed("wccftech", WCCFTECH_XML, fetched_ts=1_800_000_000)
    assert len(articles) == 3
    first = articles[0]
    assert first.tags == ["Hardware", "GPUs"]
    assert first.cover_image_url == "https://cdn.wccftech.com/wp-content/uploads/2026/11/rtx5080s-1456.jpg"
    assert "24 GB VRAM" in first.content_text


def test_kitguru_handles_leading_blank_lines_and_html_entities() -> None:
    articles = parse_feed("kitguru", KITGURU_XML, fetched_ts=1_800_000_000)
    assert len(articles) == 2
    assert articles[0].cover_image_url == "https://www.kitguru.net/wp-content/uploads/2026/11/nhd15g2.jpg"
    assert articles[1].tags == ["Software & Gaming"]


def test_guru3d_handles_missing_guid_iso_date_and_no_image() -> None:
    articles = parse_feed("guru3d", GURU3D_XML, fetched_ts=1_800_000_000)
    assert len(articles) == 2
    first = articles[0]
    assert first.dedup_key == "guru3d:https://www.guru3d.com/story/amd-rdna-5-gfx13-linux-75"
    assert first.cover_image_url is None
    expected_ts = int(datetime(2026, 11, 27, 5, 30, 0, tzinfo=UTC).timestamp())
    assert first.published_ts == expected_ts
