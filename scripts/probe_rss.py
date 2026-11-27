# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "httpx>=0.27.0",
#   "feedparser>=6.0.11",
#   "beautifulsoup4>=4.12.3",
# ]
# ///
"""
RSS 硬件新闻信源探针脚本（阶段一）
用于探测 TechPowerUp / Tom's Hardware / Wccftech / KitGuru / Guru3D 的 RSS 可用性、
更新频率、去重与分类字段、内容完整度及配图信息，并导出最新 5 条清洗样本。
"""

from __future__ import annotations

import asyncio
import email.utils
import html
import json
import os
import re
import time
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import feedparser
import httpx
from bs4 import BeautifulSoup

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DOCS_DIR = PROJECT_ROOT / "docs"

TIMEOUT_SECONDS = 15.0

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "application/rss+xml, application/atom+xml, application/xml;q=0.9, "
        "text/xml;q=0.8, */*;q=0.7"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}


@dataclass(frozen=True)
class FeedSource:
    key: str
    name: str
    url: str
    fallback_url: str | None = None


SOURCES: list[FeedSource] = [
    FeedSource(
        key="techpowerup",
        name="TechPowerUp",
        url="https://www.techpowerup.com/rss/news",
    ),
    FeedSource(
        key="tomshardware",
        name="Tom's Hardware",
        url="https://www.tomshardware.com/feeds.xml",
        fallback_url="https://www.tomshardware.com/feeds/all",
    ),
    FeedSource(
        key="wccftech",
        name="Wccftech",
        url="https://wccftech.com/feed/",
    ),
    FeedSource(
        key="kitguru",
        name="KitGuru",
        url="https://www.kitguru.net/feed/",
    ),
    FeedSource(
        key="guru3d",
        name="Guru3D",
        url="https://www.guru3d.com/rss.xml",
    ),
]


def strip_html(raw_html: str) -> str:
    if not raw_html:
        return ""
    soup = BeautifulSoup(raw_html, "html.parser")
    text = soup.get_text(separator=" ", strip=True)
    return re.sub(r"\s+", " ", text).strip()


def extract_img_urls(raw_html: str) -> list[str]:
    if not raw_html:
        return []
    soup = BeautifulSoup(raw_html, "html.parser")
    urls: list[str] = []
    for img in soup.find_all("img"):
        src = img.get("src") or img.get("data-src") or img.get("data-lazy-src")
        if src and isinstance(src, str):
            src = src.strip()
            if src and src not in urls:
                urls.append(src)
    return urls


def detect_challenge(status_code: int | None, headers: dict[str, str], body: str) -> str | None:
    lower_headers = {k.lower(): v for k, v in headers.items()}
    cf_mitigated = lower_headers.get("cf-mitigated", "")
    server = lower_headers.get("server", "").lower()
    snippet = body[:4000].lower()

    if cf_mitigated:
        return f"Cloudflare mitigated ({cf_mitigated})"
    if "just a moment" in snippet and ("cloudflare" in snippet or "cf-turnstile" in snippet or "challenge-platform" in snippet):
        return "Cloudflare challenge page"
    if "attention required" in snippet and "cloudflare" in snippet:
        return "Cloudflare block page"
    if status_code == 403 and "cloudflare" in server:
        return "HTTP 403 behind Cloudflare"
    if status_code == 403:
        return "HTTP 403 Forbidden"
    return None


def parse_entry_datetime(entry: Any) -> tuple[str | None, datetime | None, str | None]:
    """Return (raw_str, aware_utc_datetime, tz_info_note)."""
    raw_str = entry.get("published") or entry.get("updated")
    parsed_dt: datetime | None = None
    tz_note: str | None = None

    if raw_str:
        # Try RFC 2822 (RSS 2.0 pubDate)
        try:
            dt = email.utils.parsedate_to_datetime(raw_str)
            if dt.tzinfo is not None:
                tz_note = dt.tzname() or str(dt.tzinfo)
                parsed_dt = dt.astimezone(UTC)
            else:
                tz_note = "naive"
                parsed_dt = dt.replace(tzinfo=UTC)
        except Exception:
            pass

        # Try ISO 8601 (Atom / DC date)
        if parsed_dt is None:
            try:
                iso_candidate = raw_str.replace("Z", "+00:00")
                dt = datetime.fromisoformat(iso_candidate)
                if dt.tzinfo is not None:
                    tz_note = dt.tzname() or str(dt.tzinfo)
                    parsed_dt = dt.astimezone(UTC)
                else:
                    tz_note = "naive"
                    parsed_dt = dt.replace(tzinfo=UTC)
            except Exception:
                pass

    if parsed_dt is None:
        st = entry.get("published_parsed") or entry.get("updated_parsed")
        if st:
            parsed_dt = datetime(*st[:6], tzinfo=UTC)
            tz_note = "feedparser_utc_struct"

    return raw_str, parsed_dt, tz_note


async def fetch_once(url: str, trust_env: bool) -> dict[str, Any]:
    start = time.perf_counter()
    try:
        async with httpx.AsyncClient(
            headers=HEADERS,
            timeout=TIMEOUT_SECONDS,
            follow_redirects=True,
            trust_env=trust_env,
        ) as client:
            resp = await client.get(url)
        elapsed_ms = round((time.perf_counter() - start) * 1000, 1)
        resp_headers = dict(resp.headers)
        body = resp.text
        challenge = detect_challenge(resp.status_code, resp_headers, body)
        return {
            "ok": resp.status_code == 200 and challenge is None,
            "url": url,
            "final_url": str(resp.url),
            "status_code": resp.status_code,
            "elapsed_ms": elapsed_ms,
            "trust_env": trust_env,
            "content_type": resp_headers.get("content-type", ""),
            "server": resp_headers.get("server", ""),
            "cf_ray": resp_headers.get("cf-ray", ""),
            "cf_mitigated": resp_headers.get("cf-mitigated", ""),
            "content_length": len(resp.content),
            "challenge": challenge,
            "error": None,
            "body": body,
            "body_snippet": body[:500],
        }
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - start) * 1000, 1)
        return {
            "ok": False,
            "url": url,
            "final_url": None,
            "status_code": None,
            "elapsed_ms": elapsed_ms,
            "trust_env": trust_env,
            "content_type": "",
            "server": "",
            "cf_ray": "",
            "cf_mitigated": "",
            "content_length": 0,
            "challenge": None,
            "error": f"{type(exc).__name__}: {exc}",
            "body": "",
            "body_snippet": "",
        }


def analyze_feed(source: FeedSource, fetch_result: dict[str, Any], now_utc: datetime) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    # Strip leading whitespace/blank lines (e.g. KitGuru) so XML declaration starts at byte 0
    parsed = feedparser.parse(fetch_result["body"].lstrip())
    entries = parsed.entries
    bozo = bool(parsed.get("bozo", False))
    bozo_exc = str(parsed.get("bozo_exception", "")) if bozo else None

    cutoff_24h = now_utc - timedelta(hours=24)

    total_entries = len(entries)
    entries_24h = 0
    raw_date_samples: list[str] = []
    tz_notes: Counter[str] = Counter()
    parsed_dts: list[datetime] = []

    id_fields_present: Counter[str] = Counter()
    ids_seen: list[str] = []
    links_seen: list[str] = []

    entries_with_tags = 0
    tag_counter: Counter[str] = Counter()

    summary_lengths: list[int] = []
    content_lengths: list[int] = []
    summary_truncation_hits = 0
    content_truncation_hits = 0

    img_field_counts: Counter[str] = Counter()
    entries_with_any_img = 0

    samples: list[dict[str, Any]] = []

    trunc_pattern = re.compile(
        r"(\[\s*(?:\.\.\.|…)\s*\]|read more|read full story|read full article|continue reading|more\s*»|\.\.\.$)",
        re.IGNORECASE,
    )

    for idx, entry in enumerate(entries):
        raw_dt, dt_utc, tz_note = parse_entry_datetime(entry)
        if raw_dt and len(raw_date_samples) < 3:
            raw_date_samples.append(raw_dt)
        if tz_note:
            tz_notes[tz_note] += 1
        if dt_utc is not None:
            parsed_dts.append(dt_utc)
            if dt_utc >= cutoff_24h:
                entries_24h += 1

        # ID / Dedup fields
        for f in ("id", "guid", "link"):
            if entry.get(f):
                id_fields_present[f] += 1
        if entry.get("id"):
            ids_seen.append(str(entry.get("id")))
        if entry.get("link"):
            links_seen.append(str(entry.get("link")))

        # Tags / Categories
        raw_tags = entry.get("tags") or []
        entry_tags: list[str] = []
        for t in raw_tags:
            term = t.get("term") or t.get("label")
            if term and isinstance(term, str):
                term = html.unescape(term.strip())
                if term and term not in entry_tags:
                    entry_tags.append(term)
                    tag_counter[term] += 1
        if entry_tags:
            entries_with_tags += 1

        # Summary & Content
        raw_summary = entry.get("summary") or ""
        summary_text = strip_html(raw_summary)
        if summary_text:
            summary_lengths.append(len(summary_text))
            if trunc_pattern.search(summary_text[-80:]):
                summary_truncation_hits += 1

        content_items = [
            c.get("value", "")
            for c in (entry.get("content") or [])
            if isinstance(c, dict) and c.get("value")
        ]
        # Some feeds (e.g. Future PLC / Tom's Hardware) expose both <dc:description> (author bio,
        # HTML-escaped as '&lt;p&gt;...') and <content:encoded> ('<article>...') in entry.content.
        # Prefer the actual article body when multiple content blocks are present.
        if len(content_items) > 1:
            article_blocks = [
                v for v in content_items if "<article" in v.lower() or not v.lstrip().startswith("&lt;")
            ]
            raw_content = "\n".join(article_blocks) if article_blocks else content_items[-1]
        else:
            raw_content = content_items[0] if content_items else ""
        content_text = strip_html(raw_content)
        if content_text:
            content_lengths.append(len(content_text))
            if trunc_pattern.search(content_text[-140:]):
                content_truncation_hits += 1

        # Images
        media_content_urls = [
            m.get("url")
            for m in (entry.get("media_content") or [])
            if isinstance(m, dict) and m.get("url")
        ]
        media_thumb_urls = [
            m.get("url")
            for m in (entry.get("media_thumbnail") or [])
            if isinstance(m, dict) and m.get("url")
        ]
        enclosure_img_urls = [
            e.get("href") or e.get("url")
            for e in (entry.get("enclosures") or [])
            if isinstance(e, dict)
            and (e.get("href") or e.get("url"))
            and (
                str(e.get("type", "")).startswith("image/")
                or re.search(r"\.(jpe?g|png|webp|gif)(\?|$)", str(e.get("href") or e.get("url")), re.I)
            )
        ]
        summary_img_urls = extract_img_urls(raw_summary)
        content_img_urls = extract_img_urls(raw_content)

        if media_content_urls:
            img_field_counts["media_content"] += 1
        if media_thumb_urls:
            img_field_counts["media_thumbnail"] += 1
        if enclosure_img_urls:
            img_field_counts["enclosures"] += 1
        if summary_img_urls:
            img_field_counts["summary_img"] += 1
        if content_img_urls:
            img_field_counts["content_img"] += 1

        all_imgs: list[str] = []
        for u in (
            media_content_urls
            + media_thumb_urls
            + enclosure_img_urls
            + content_img_urls
            + summary_img_urls
        ):
            if u and u not in all_imgs:
                all_imgs.append(u)
        if all_imgs:
            entries_with_any_img += 1

        if idx < 5:
            sample_obj: dict[str, Any] = {
                "title": strip_html(entry.get("title") or ""),
                "published_raw": raw_dt,
                "published_utc": dt_utc.isoformat() if dt_utc else None,
                "author": entry.get("author"),
                "id": entry.get("id"),
                "link": entry.get("link"),
                "tags": entry_tags,
                "summary_text": summary_text,
                "summary_length": len(summary_text),
                "has_content_field": bool(content_text),
                "content_length": len(content_text),
                "cover_image": all_imgs[0] if all_imgs else None,
                "image_sources": {
                    "media_content": media_content_urls,
                    "media_thumbnail": media_thumb_urls,
                    "enclosures": enclosure_img_urls,
                    "summary_img": summary_img_urls,
                    "content_img": content_img_urls,
                },
            }
            if content_text and content_text != summary_text:
                sample_obj["content_text"] = content_text
            samples.append(sample_obj)

    def length_stats(vals: list[int]) -> dict[str, Any]:
        if not vals:
            return {"count": 0, "min": 0, "avg": 0.0, "max": 0}
        return {
            "count": len(vals),
            "min": min(vals),
            "avg": round(sum(vals) / len(vals), 1),
            "max": max(vals),
        }

    metrics = {
        "feed_version": parsed.get("version") or None,
        "feed_title": parsed.feed.get("title") if hasattr(parsed, "feed") else None,
        "bozo": bozo,
        "bozo_exception": bozo_exc,
        "total_entries": total_entries,
        "entries_last_24h": entries_24h,
        "newest_entry_utc": max(parsed_dts).isoformat() if parsed_dts else None,
        "oldest_entry_utc": min(parsed_dts).isoformat() if parsed_dts else None,
        "raw_date_samples": raw_date_samples,
        "timezones": dict(tz_notes),
        "dedup_fields": {
            "presence": dict(id_fields_present),
            "unique_ids": len(set(ids_seen)),
            "unique_links": len(set(links_seen)),
            "sample_id": ids_seen[0] if ids_seen else None,
            "sample_link": links_seen[0] if links_seen else None,
        },
        "classification": {
            "entries_with_tags": entries_with_tags,
            "unique_tag_count": len(tag_counter),
            "top_tags": tag_counter.most_common(25),
        },
        "content_completeness": {
            "summary": length_stats(summary_lengths),
            "summary_truncation_hits": summary_truncation_hits,
            "content": length_stats(content_lengths),
            "content_truncation_hits": content_truncation_hits,
        },
        "images": {
            "entries_with_any_image": entries_with_any_img,
            "coverage_ratio": round(entries_with_any_img / total_entries, 3) if total_entries else 0.0,
            "by_field": dict(img_field_counts),
        },
    }
    return metrics, samples


async def probe_source(source: FeedSource, has_env_proxy: bool, now_utc: datetime) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    # 1) Test direct (without proxy) and with env proxy (if configured) to observe proxy necessity
    attempts: list[dict[str, Any]] = []

    async def try_url(target_url: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        url_attempts: list[dict[str, Any]] = []
        direct_res = await fetch_once(target_url, trust_env=False)
        url_attempts.append({k: v for k, v in direct_res.items() if k != "body"})

        proxy_res = None
        if has_env_proxy:
            proxy_res = await fetch_once(target_url, trust_env=True)
            url_attempts.append({k: v for k, v in proxy_res.items() if k != "body"})

        chosen = None
        if direct_res["ok"]:
            chosen = direct_res
        elif proxy_res and proxy_res["ok"]:
            chosen = proxy_res
        else:
            chosen = proxy_res or direct_res
        return chosen, url_attempts

    chosen, primary_attempts = await try_url(source.url)
    attempts.extend(primary_attempts)

    used_fallback = False
    metrics = None
    samples: list[dict[str, Any]] = []

    if chosen and chosen["ok"]:
        metrics, samples = analyze_feed(source, chosen, now_utc)
        if metrics["total_entries"] == 0 and source.fallback_url:
            fb_chosen, fb_attempts = await try_url(source.fallback_url)
            attempts.extend(fb_attempts)
            if fb_chosen and fb_chosen["ok"]:
                fb_metrics, fb_samples = analyze_feed(source, fb_chosen, now_utc)
                if fb_metrics["total_entries"] > 0:
                    chosen = fb_chosen
                    metrics = fb_metrics
                    samples = fb_samples
                    used_fallback = True
    elif source.fallback_url:
        fb_chosen, fb_attempts = await try_url(source.fallback_url)
        attempts.extend(fb_attempts)
        if fb_chosen and fb_chosen["ok"]:
            fb_metrics, fb_samples = analyze_feed(source, fb_chosen, now_utc)
            chosen = fb_chosen
            metrics = fb_metrics
            samples = fb_samples
            used_fallback = True

    direct_primary = next((a for a in primary_attempts if not a["trust_env"]), None)
    proxy_primary = next((a for a in primary_attempts if a["trust_env"]), None)

    result = {
        "key": source.key,
        "name": source.name,
        "primary_url": source.url,
        "fallback_url": source.fallback_url,
        "used_fallback": used_fallback,
        "active_url": chosen["final_url"] if chosen else source.url,
        "success": bool(chosen and chosen["ok"] and metrics and metrics["total_entries"] > 0),
        "network_summary": {
            "direct_ok": bool(direct_primary and direct_primary["ok"]),
            "direct_status": direct_primary["status_code"] if direct_primary else None,
            "direct_elapsed_ms": direct_primary["elapsed_ms"] if direct_primary else None,
            "direct_error": direct_primary["error"] if direct_primary else None,
            "proxy_configured": has_env_proxy,
            "proxy_ok": bool(proxy_primary and proxy_primary["ok"]),
            "proxy_status": proxy_primary["status_code"] if proxy_primary else None,
            "proxy_elapsed_ms": proxy_primary["elapsed_ms"] if proxy_primary else None,
            "proxy_error": proxy_primary["error"] if proxy_primary else None,
            "chosen_method": (
                "httpx (direct)"
                if (chosen and not chosen["trust_env"])
                else "httpx (env proxy)"
            ),
            "chosen_status": chosen["status_code"] if chosen else None,
            "chosen_elapsed_ms": chosen["elapsed_ms"] if chosen else None,
            "content_type": chosen["content_type"] if chosen else "",
            "server": chosen["server"] if chosen else "",
            "challenge": chosen["challenge"] if chosen else None,
            "body_snippet_on_failure": (
                chosen["body_snippet"] if (chosen and not chosen["ok"]) else None
            ),
        },
        "attempts": attempts,
        "metrics": metrics,
    }
    return result, samples


async def main() -> None:
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    now_utc = datetime.now(UTC)
    has_env_proxy = bool(
        os.environ.get("https_proxy")
        or os.environ.get("HTTPS_PROXY")
        or os.environ.get("http_proxy")
        or os.environ.get("HTTP_PROXY")
        or os.environ.get("all_proxy")
        or os.environ.get("ALL_PROXY")
    )

    tasks = [probe_source(src, has_env_proxy, now_utc) for src in SOURCES]
    results_and_samples = await asyncio.gather(*tasks)

    probe_summary: dict[str, Any] = {
        "probed_at_utc": now_utc.isoformat(),
        "has_env_proxy": has_env_proxy,
        "sources": [],
    }
    samples_output: dict[str, Any] = {
        "probed_at_utc": now_utc.isoformat(),
        "sources": {},
    }

    for res, samples in results_and_samples:
        probe_summary["sources"].append(res)
        samples_output["sources"][res["key"]] = {
            "name": res["name"],
            "feed_url": res["active_url"],
            "success": res["success"],
            "sample_count": len(samples),
            "samples": samples,
        }

    samples_path = DOCS_DIR / "rss_samples.json"
    samples_path.write_text(
        json.dumps(samples_output, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # Print full JSON summary to stdout for inspection / report generation
    print(json.dumps(probe_summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
