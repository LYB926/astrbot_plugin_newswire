"""Async RSS feed fetcher with per-source proxy isolation and conditional requests."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

import httpx

from .config import NewswireConfig
from .models import RawArticle, SourceState
from .parser import parse_feed
from .sources import SourceSpec

DEFAULT_TIMEOUT_SECONDS = 15.0

DEFAULT_HEADERS: dict[str, str] = {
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


@dataclass
class FetchOutcome:
    """Result of fetching and parsing one RSS source."""

    source: SourceSpec
    ok: bool
    status_code: int | None = None
    not_modified: bool = False
    used_proxy: bool = False
    elapsed_ms: float = 0.0
    etag: str | None = None
    last_modified: str | None = None
    articles: list[RawArticle] | None = None
    error: str | None = None


def detect_anti_bot_block(
    status_code: int,
    headers: httpx.Headers,
    body: str,
) -> str | None:
    cf_mitigated = headers.get("cf-mitigated", "")
    server = headers.get("server", "").lower()
    snippet = body[:3000].lower()

    if cf_mitigated:
        return f"Cloudflare mitigated ({cf_mitigated})"
    if "just a moment" in snippet and (
        "cloudflare" in snippet or "cf-turnstile" in snippet or "challenge-platform" in snippet
    ):
        return "Cloudflare challenge page"
    if "attention required" in snippet and "cloudflare" in snippet:
        return "Cloudflare block page"
    if status_code == 403 and "cloudflare" in server:
        return "HTTP 403 behind Cloudflare"
    if status_code == 403:
        return "HTTP 403 Forbidden"
    return None


class FeedFetcher:
    """Fetches enabled RSS sources concurrently with isolated direct/proxy clients."""

    def __init__(
        self,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        direct_client: httpx.AsyncClient | None = None,
        proxy_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._timeout = timeout
        self._injected_direct = direct_client
        self._injected_proxy = proxy_client

    def _build_client(self, proxy_url: str | None = None) -> httpx.AsyncClient:
        kwargs: dict = {
            "headers": DEFAULT_HEADERS,
            "timeout": self._timeout,
            "follow_redirects": True,
            "trust_env": False,
        }
        if proxy_url:
            kwargs["proxy"] = proxy_url
        return httpx.AsyncClient(**kwargs)

    async def _fetch_url(
        self,
        client: httpx.AsyncClient,
        source: SourceSpec,
        url: str,
        state: SourceState | None,
        used_proxy: bool,
        fetched_ts: int,
    ) -> FetchOutcome:
        req_headers: dict[str, str] = {}
        if state:
            if state.etag:
                req_headers["If-None-Match"] = state.etag
            if state.last_modified:
                req_headers["If-Modified-Since"] = state.last_modified

        start = time.perf_counter()
        try:
            resp = await client.get(url, headers=req_headers)
        except Exception as exc:
            elapsed_ms = round((time.perf_counter() - start) * 1000, 1)
            return FetchOutcome(
                source=source,
                ok=False,
                used_proxy=used_proxy,
                elapsed_ms=elapsed_ms,
                error=f"{type(exc).__name__}: {exc}",
            )

        elapsed_ms = round((time.perf_counter() - start) * 1000, 1)
        etag = resp.headers.get("etag") or (state.etag if state else None)
        last_modified = resp.headers.get("last-modified") or (
            state.last_modified if state else None
        )

        if resp.status_code == 304:
            return FetchOutcome(
                source=source,
                ok=True,
                status_code=304,
                not_modified=True,
                used_proxy=used_proxy,
                elapsed_ms=elapsed_ms,
                etag=etag,
                last_modified=last_modified,
                articles=[],
            )

        body = resp.text
        block_reason = detect_anti_bot_block(resp.status_code, resp.headers, body)
        if block_reason:
            return FetchOutcome(
                source=source,
                ok=False,
                status_code=resp.status_code,
                used_proxy=used_proxy,
                elapsed_ms=elapsed_ms,
                error=block_reason,
            )

        if resp.status_code != 200:
            return FetchOutcome(
                source=source,
                ok=False,
                status_code=resp.status_code,
                used_proxy=used_proxy,
                elapsed_ms=elapsed_ms,
                error=f"HTTP {resp.status_code}",
            )

        articles = parse_feed(source.key, body, fetched_ts=fetched_ts)
        return FetchOutcome(
            source=source,
            ok=True,
            status_code=resp.status_code,
            not_modified=False,
            used_proxy=used_proxy,
            elapsed_ms=elapsed_ms,
            etag=etag,
            last_modified=last_modified,
            articles=articles,
        )

    async def fetch_source(
        self,
        source: SourceSpec,
        client: httpx.AsyncClient,
        state: SourceState | None = None,
        used_proxy: bool = False,
        fetched_ts: int | None = None,
    ) -> FetchOutcome:
        ts = int(fetched_ts if fetched_ts is not None else time.time())
        outcome = await self._fetch_url(client, source, source.url, state, used_proxy, ts)
        if (
            not outcome.ok or (not outcome.not_modified and not (outcome.articles or []))
        ) and source.fallback_url:
            fb_outcome = await self._fetch_url(
                client, source, source.fallback_url, None, used_proxy, ts
            )
            if fb_outcome.ok and (fb_outcome.not_modified or fb_outcome.articles):
                return fb_outcome
        return outcome

    async def fetch_all(
        self,
        config: NewswireConfig,
        states: dict[str, SourceState] | None = None,
        fetched_ts: int | None = None,
    ) -> list[FetchOutcome]:
        """Fetch all enabled sources concurrently using per-source proxy isolation."""
        ts = int(fetched_ts if fetched_ts is not None else time.time())
        state_map = states or {}
        specs = config.active_source_specs()
        if not specs:
            return []

        need_direct = any(not config.should_use_proxy(s.key) for s in specs)
        need_proxy = any(config.should_use_proxy(s.key) for s in specs)

        own_direct = need_direct and self._injected_direct is None
        own_proxy = need_proxy and self._injected_proxy is None

        direct_client = self._injected_direct or (self._build_client() if own_direct else None)
        proxy_client = self._injected_proxy or (
            self._build_client(config.proxy_url) if own_proxy else None
        )

        try:
            tasks = []
            for spec in specs:
                use_proxy = config.should_use_proxy(spec.key)
                client = proxy_client if use_proxy else direct_client
                assert client is not None
                tasks.append(
                    self.fetch_source(
                        source=spec,
                        client=client,
                        state=state_map.get(spec.key),
                        used_proxy=use_proxy,
                        fetched_ts=ts,
                    )
                )
            return list(await asyncio.gather(*tasks))
        finally:
            if own_direct and direct_client is not None:
                await direct_client.aclose()
            if own_proxy and proxy_client is not None:
                await proxy_client.aclose()
