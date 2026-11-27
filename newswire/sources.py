"""Registry of built-in and user-defined hardware RSS sources."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

_PROXY_TRUE_TOKENS = frozenset({"proxy", "代理", "true", "1", "yes"})
_PROXY_FALSE_TOKENS = frozenset({"direct", "直连", "false", "0", "no"})
_SLUG_RE = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class SourceSpec:
    key: str
    name: str
    url: str
    fallback_url: str | None = None
    content_priority: int = 1
    image_priority: int = 1
    use_proxy: bool | None = None
    is_custom: bool = False


SOURCES: dict[str, SourceSpec] = {
    "techpowerup": SourceSpec(
        key="techpowerup",
        name="TechPowerUp",
        url="https://www.techpowerup.com/rss/news",
        content_priority=3,
        image_priority=2,
    ),
    "tomshardware": SourceSpec(
        key="tomshardware",
        name="Tom's Hardware",
        url="https://www.tomshardware.com/feeds.xml",
        fallback_url="https://www.tomshardware.com/feeds/all",
        content_priority=5,
        image_priority=4,
    ),
    "wccftech": SourceSpec(
        key="wccftech",
        name="Wccftech",
        url="https://wccftech.com/feed/",
        content_priority=2,
        image_priority=3,
    ),
    "kitguru": SourceSpec(
        key="kitguru",
        name="KitGuru",
        url="https://www.kitguru.net/feed/",
        content_priority=4,
        image_priority=1,
    ),
    "guru3d": SourceSpec(
        key="guru3d",
        name="Guru3D",
        url="https://www.guru3d.com/rss.xml",
        content_priority=1,
        image_priority=0,
    ),
}

ALL_SOURCE_KEYS: tuple[str, ...] = tuple(SOURCES.keys())

DEFAULT_RSS_SOURCE_ENTRIES: tuple[str, ...] = (
    "TechPowerUp|https://www.techpowerup.com/rss/news",
    "Tom's Hardware|https://www.tomshardware.com/feeds.xml",
    "Wccftech|https://wccftech.com/feed/|proxy",
    "KitGuru|https://www.kitguru.net/feed/",
    "Guru3D|https://www.guru3d.com/rss.xml",
)


def _normalize_feed_match_key(url: str) -> str:
    parsed = urlsplit(url.strip())
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    path = (parsed.path or "/").rstrip("/") or "/"
    query = f"?{parsed.query}" if parsed.query else ""
    return f"{host}{path}{query}"


_BUILTIN_BY_FEED_KEY: dict[str, SourceSpec] = {}
for _spec in SOURCES.values():
    _BUILTIN_BY_FEED_KEY[_normalize_feed_match_key(_spec.url)] = _spec
    if _spec.fallback_url:
        _BUILTIN_BY_FEED_KEY[_normalize_feed_match_key(_spec.fallback_url)] = _spec


def _is_http_url(text: str) -> bool:
    if not text:
        return False
    parsed = urlsplit(text)
    return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)


def _default_name_from_url(url: str) -> str:
    host = (urlsplit(url).hostname or "").strip().lower()
    if host.startswith("www."):
        host = host[4:]
    return host or "Custom RSS"


def make_custom_source_key(url: str) -> str:
    """Create a deterministic, collision-free source_key from a custom feed URL."""
    parsed = urlsplit(url.strip())
    host = (parsed.hostname or "feed").lower()
    if host.startswith("www."):
        host = host[4:]
    slug = _SLUG_RE.sub("_", host).strip("_")[:24] or "feed"
    norm = f"{parsed.scheme.lower()}://{host}{parsed.path or '/'}?{parsed.query}"
    digest = hashlib.sha1(norm.encode("utf-8")).hexdigest()[:8]
    return f"custom:{slug}_{digest}"


def parse_custom_source_entry(raw: str) -> SourceSpec | None:
    """Parse an RSS entry string into a SourceSpec.

    Recognizes the 5 built-in feeds automatically (preserving their specialized
    parser/filter keys and fallback URLs) while honoring user-specified display
    names and ``|proxy`` flags.

    Supported formats:
    - ``https://example.com/feed.xml`` (direct, auto-named from host)
    - ``https://example.com/feed.xml|proxy`` (proxied, auto-named from host)
    - ``Site Name|https://example.com/feed.xml`` (direct)
    - ``Site Name|https://example.com/feed.xml|proxy`` (proxied)
    """
    text = (raw or "").strip().replace("｜", "|")
    if not text:
        return None

    parts = [p.strip() for p in text.split("|") if p.strip()]
    if not parts:
        return None

    name = ""
    url = ""
    use_proxy = False

    if len(parts) == 1:
        url = parts[0]
    elif len(parts) == 2:
        if _is_http_url(parts[0]) and parts[1].lower() in (_PROXY_TRUE_TOKENS | _PROXY_FALSE_TOKENS):
            url = parts[0]
            use_proxy = parts[1].lower() in _PROXY_TRUE_TOKENS
        else:
            name, url = parts[0], parts[1]
    else:
        name, url = parts[0], parts[1]
        use_proxy = parts[2].lower() in _PROXY_TRUE_TOKENS

    if not _is_http_url(url):
        return None

    builtin = _BUILTIN_BY_FEED_KEY.get(_normalize_feed_match_key(url))
    if builtin is not None:
        return SourceSpec(
            key=builtin.key,
            name=name or builtin.name,
            url=url,
            fallback_url=builtin.fallback_url,
            content_priority=builtin.content_priority,
            image_priority=builtin.image_priority,
            use_proxy=use_proxy,
            is_custom=False,
        )

    final_name = name or _default_name_from_url(url)
    return SourceSpec(
        key=make_custom_source_key(url),
        name=final_name,
        url=url,
        content_priority=2,
        image_priority=2,
        use_proxy=use_proxy,
        is_custom=True,
    )


def get_source(
    source_key: str,
    extra_sources: Mapping[str, SourceSpec] | None = None,
) -> SourceSpec | None:
    if extra_sources and source_key in extra_sources:
        return extra_sources[source_key]
    return SOURCES.get(source_key)


def get_source_name(
    source_key: str,
    extra_sources: Mapping[str, SourceSpec] | None = None,
) -> str:
    spec = get_source(source_key, extra_sources)
    return spec.name if spec else source_key
