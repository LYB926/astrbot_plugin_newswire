"""RSS 2.0 / Atom XML parser built on lxml + BeautifulSoup4 (no feedparser)."""

from __future__ import annotations

import email.utils
import html
import re
import time
from datetime import UTC, datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from bs4 import BeautifulSoup
from lxml import etree

from .models import RawArticle

_TRACKING_PARAMS = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "utm_id",
        "ref",
        "fbclid",
        "gclid",
        "mc_cid",
        "mc_eid",
        "ocid",
        "ns_mchannel",
        "ns_source",
    }
)

_IMAGE_EXT_RE = re.compile(r"\.(jpe?g|png|webp|gif|avif)(\?|$)", re.IGNORECASE)
_THUMB_RE = re.compile(r"_thm\.(jpe?g|png|webp|gif)(\?|$)", re.IGNORECASE)

# Trailing promotional footers commonly appended in Tom's Hardware full-text RSS bodies.
_TH_FOOTER_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"Follow\s+Tom'?s\s+Hardware\s+on\s+Google\s+News.*$",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"Download\s+the\s+Tom'?s\s+Hardware\s+app.*$",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"Get\s+Tom'?s\s+Hardware'?s\s+best\s+news\s+and\s+in-depth\s+reviews.*$",
        re.IGNORECASE | re.DOTALL,
    ),
)


def normalize_url(url: str) -> str:
    """Canonicalize article URLs for stable deduplication."""
    raw = (url or "").strip()
    if not raw:
        return ""
    parts = urlsplit(raw)
    scheme = (parts.scheme or "https").lower()
    netloc = parts.netloc.lower()
    path = parts.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    query_pairs = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_PARAMS and not k.lower().startswith("utm_")
    ]
    query = urlencode(query_pairs, doseq=True)
    return urlunsplit((scheme, netloc, path, query, ""))


def strip_html(raw_html: str) -> str:
    """Strip HTML tags cleanly and normalize whitespace."""
    if not raw_html:
        return ""
    soup = BeautifulSoup(raw_html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = soup.get_text(separator=" ", strip=True)
    return re.sub(r"\s+", " ", text).strip()


def extract_img_urls(raw_html: str) -> list[str]:
    """Extract unique HTTP(S) image URLs from an HTML fragment."""
    if not raw_html:
        return []
    soup = BeautifulSoup(raw_html, "html.parser")
    urls: list[str] = []
    for img in soup.find_all("img"):
        src = img.get("src") or img.get("data-src") or img.get("data-lazy-src")
        if not src or not isinstance(src, str):
            continue
        candidate = src.strip()
        if candidate.startswith(("http://", "https://")) and candidate not in urls:
            urls.append(candidate)
    return urls


def parse_datetime_to_utc_ts(raw: str | None, fallback_ts: int) -> int:
    """Parse RFC 2822 or ISO 8601 date string into UTC unix timestamp (seconds)."""
    if not raw or not raw.strip():
        return fallback_ts
    text = raw.strip()

    # 1. RFC 2822 (RSS 2.0 pubDate: TPU, TH, Wccftech, KitGuru)
    try:
        dt = email.utils.parsedate_to_datetime(text)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return int(dt.astimezone(UTC).timestamp())
    except Exception:
        pass

    # 2. ISO 8601 (Guru3D / Atom / Dublin Core)
    try:
        iso_candidate = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return int(dt.astimezone(UTC).timestamp())
    except Exception:
        return fallback_ts


def _first_child_text(node: etree._Element, local_names: tuple[str, ...]) -> str:
    for name in local_names:
        matches = node.xpath(f"./*[local-name()='{name}']")
        for elem in matches:
            text = "".join(elem.itertext()).strip()
            if text:
                return text
    return ""


def _parse_bool_flag(node: etree._Element, local_name: str) -> bool:
    raw = _first_child_text(node, (local_name,))
    return raw.lower() in {"true", "1", "yes"}


def _extract_tags(node: etree._Element) -> list[str]:
    tags: list[str] = []
    for elem in node.xpath("./*[local-name()='category']"):
        raw = "".join(elem.itertext()).strip() or (elem.get("term") or "").strip()
        if not raw:
            continue
        cleaned = html.unescape(raw).strip()
        if cleaned and cleaned not in tags:
            tags.append(cleaned)
    return tags


def _extract_link(node: etree._Element) -> str:
    # RSS 2.0 <link>text</link> or Atom <link href="..."/>
    for elem in node.xpath("./*[local-name()='link']"):
        href = (elem.get("href") or "").strip()
        rel = (elem.get("rel") or "alternate").strip().lower()
        if href and rel in {"alternate", ""}:
            return href
        text = (elem.text or "").strip()
        if text:
            return text
    # Fallback: any link with href
    for elem in node.xpath("./*[local-name()='link']"):
        href = (elem.get("href") or "").strip()
        if href:
            return href
    return ""


def _pick_best_image(
    node: etree._Element,
    raw_content: str,
    raw_summary: str,
) -> str | None:
    """Select highest-quality cover image URL using source-tested priority."""
    # 1. <media:content url="..."> (Tom's Hardware 1920px / Wccftech 1456px)
    media_contents: list[tuple[int, str]] = []
    for elem in node.xpath(".//*[local-name()='content' and @url]"):
        # Skip <content:encoded> which doesn't have @url anyway
        url = (elem.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        medium = (elem.get("medium") or "").lower()
        mtype = (elem.get("type") or "").lower()
        if medium == "video" or (mtype and not mtype.startswith("image/")):
            continue
        try:
            width = int(elem.get("width") or 0)
        except ValueError:
            width = 0
        media_contents.append((width, url))
    if media_contents:
        media_contents.sort(key=lambda item: item[0], reverse=True)
        return media_contents[0][1]

    # 2. <enclosure url="..." type="image/..."> (TechPowerUp full-res image)
    enclosure_imgs: list[str] = []
    for elem in node.xpath("./*[local-name()='enclosure']"):
        url = (elem.get("url") or elem.get("href") or "").strip()
        mtype = (elem.get("type") or "").lower()
        if not url.startswith(("http://", "https://")):
            continue
        if mtype.startswith("image/") or _IMAGE_EXT_RE.search(url):
            enclosure_imgs.append(url)
    for url in enclosure_imgs:
        if not _THUMB_RE.search(url):
            return url
    if enclosure_imgs:
        return enclosure_imgs[0]

    # 3. <media:thumbnail url="...">
    for elem in node.xpath(".//*[local-name()='thumbnail' and @url]"):
        url = (elem.get("url") or "").strip()
        if url.startswith(("http://", "https://")):
            return url

    # 4. <img> inside <content:encoded> (KitGuru)
    content_imgs = extract_img_urls(raw_content)
    for url in content_imgs:
        if not _THUMB_RE.search(url):
            return url
    if content_imgs:
        return content_imgs[0]

    # 5. <img> inside <description> (prefer non-thumbnail)
    summary_imgs = extract_img_urls(raw_summary)
    for url in summary_imgs:
        if not _THUMB_RE.search(url):
            return url
    if summary_imgs:
        return summary_imgs[0]

    return None


def _clean_source_content(source_key: str, text: str) -> str:
    if not text:
        return ""
    cleaned = text
    if source_key == "tomshardware":
        for pat in _TH_FOOTER_PATTERNS:
            cleaned = pat.sub("", cleaned).strip()
    return cleaned


def parse_feed(
    source_key: str,
    xml_text: str,
    fetched_ts: int | None = None,
) -> list[RawArticle]:
    """Parse an RSS 2.0 or Atom XML document into normalized RawArticle objects."""
    if not xml_text or not xml_text.strip():
        return []

    now_ts = int(fetched_ts if fetched_ts is not None else time.time())
    # Strip UTF-8 BOM and leading blank lines (notably KitGuru)
    cleaned_xml = xml_text.lstrip("\ufeff \t\r\n")
    if not cleaned_xml:
        return []

    parser = etree.XMLParser(recover=True, resolve_entities=False, no_network=True)
    root = etree.fromstring(cleaned_xml.encode("utf-8", errors="replace"), parser=parser)
    if root is None:
        return []

    nodes = root.xpath("//*[local-name()='item']")
    is_atom = False
    if not nodes:
        nodes = root.xpath("//*[local-name()='entry']")
        is_atom = bool(nodes)

    articles: list[RawArticle] = []
    seen_keys: set[str] = set()

    for node in nodes:
        raw_title = _first_child_text(node, ("title",))
        title = strip_html(html.unescape(raw_title))
        raw_link = _extract_link(node)
        canonical_url = normalize_url(raw_link)
        guid = _first_child_text(node, ("guid", "id"))

        if not title or (not canonical_url and not guid):
            continue

        dedup_token = guid or canonical_url
        dedup_key = f"{source_key}:{dedup_token}"
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)

        raw_date = _first_child_text(
            node,
            ("pubDate", "published", "updated", "date"),
        )
        published_ts = parse_datetime_to_utc_ts(raw_date, fallback_ts=now_ts)

        author = _first_child_text(node, ("creator", "author")) or None
        if author and is_atom:
            author_name = _first_child_text(node, ("name",))
            if author_name:
                author = author_name

        tags = _extract_tags(node)

        # Strictly separate <description>/<summary> from <content:encoded>/<content>
        # so Tom's Hardware <dc:description> author bio is never pulled into article text.
        if is_atom:
            raw_summary = _first_child_text(node, ("summary",))
            raw_content = _first_child_text(node, ("content",))
        else:
            raw_summary = ""
            for elem in node.xpath("./description"):
                text = "".join(elem.itertext()).strip()
                if text:
                    raw_summary = text
                    break
            raw_content = _first_child_text(node, ("encoded",))

        summary_text = strip_html(raw_summary)
        content_text = _clean_source_content(source_key, strip_html(raw_content))
        cover_image_url = _pick_best_image(node, raw_content, raw_summary)

        is_paid = _parse_bool_flag(node, "isPaid")
        is_sponsored = _parse_bool_flag(node, "isSponsored")

        articles.append(
            RawArticle(
                source_key=source_key,
                dedup_key=dedup_key,
                canonical_url=canonical_url or raw_link,
                title=title,
                author=author,
                published_ts=published_ts,
                fetched_ts=now_ts,
                tags=tags,
                summary_text=summary_text,
                content_text=content_text,
                cover_image_url=cover_image_url,
                is_paid=is_paid,
                is_sponsored=is_sponsored,
            )
        )

    return articles
