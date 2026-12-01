"""Plugin configuration validation and normalization."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator

from .sources import (
    ALL_SOURCE_KEYS,
    DEFAULT_RSS_SOURCE_ENTRIES,
    SOURCES,
    SourceSpec,
    parse_custom_source_entry,
)

DEFAULT_BRIEFING_TITLE = "RSS新闻专线"

_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_DEFAULT_TIMEZONE = "Asia/Shanghai"


def _clamp_int(value: Any, default: int, low: int, high: int) -> int:
    try:
        num = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, num))


def _dedup_strings(items: Any) -> list[str]:
    if not isinstance(items, (list, tuple, set)):
        return []
    seen: set[str] = set()
    result: list[str] = []
    for raw in items:
        if raw is None:
            continue
        text = str(raw).strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


class NewswireConfig(BaseModel):
    """Normalized runtime settings loaded from AstrBotConfig."""

    briefing_title: str = DEFAULT_BRIEFING_TITLE
    triage_provider_ids: list[str] = Field(default_factory=list)
    editor_provider_ids: list[str] = Field(default_factory=list)
    target_sessions: list[str] = Field(default_factory=list)
    render_mode: str = "image"
    font_size: str = "large"
    daily_push_time: str = "08:30"
    headline_count: int = 3
    brief_count: int = 7
    candidate_pool_limit: int = 30
    rss_sources: list[str] = Field(default_factory=lambda: list(DEFAULT_RSS_SOURCE_ENTRIES))
    proxy_url: str = ""
    poll_interval_hours: int = 4
    lookback_hours: int = 24
    max_total_items_for_llm: int = 60
    timezone: str = _DEFAULT_TIMEZONE

    @field_validator("briefing_title", mode="before")
    @classmethod
    def _clean_briefing_title(cls, v: Any) -> str:
        text = str(v).strip() if v is not None else ""
        return text or DEFAULT_BRIEFING_TITLE

    @field_validator("triage_provider_ids", "editor_provider_ids", mode="before")
    @classmethod
    def _clean_provider_ids(cls, v: Any) -> list[str]:
        if isinstance(v, str):
            text = v.strip()
            return [text] if text else []
        return _dedup_strings(v)

    @field_validator("proxy_url", mode="before")
    @classmethod
    def _clean_str(cls, v: Any) -> str:
        return str(v).strip() if v is not None else ""

    @field_validator("target_sessions", mode="before")
    @classmethod
    def _clean_sessions(cls, v: Any) -> list[str]:
        return _dedup_strings(v)

    @field_validator("render_mode", mode="before")
    @classmethod
    def _clean_render_mode(cls, v: Any) -> str:
        text = str(v).strip().lower() if v is not None else "image"
        return text if text in {"image", "text"} else "image"

    @field_validator("font_size", mode="before")
    @classmethod
    def _clean_font_size(cls, v: Any) -> str:
        text = str(v).strip().lower() if v is not None else "large"
        return text if text in {"small", "medium", "large"} else "large"

    @field_validator("rss_sources", mode="before")
    @classmethod
    def _clean_rss_sources(cls, v: Any) -> list[str]:
        return _dedup_strings(v)

    @field_validator("daily_push_time", mode="before")
    @classmethod
    def _clean_push_time(cls, v: Any) -> str:
        text = str(v).strip() if v is not None else ""
        if not text:
            return ""
        m = _TIME_RE.match(text)
        if not m:
            return "08:30"
        return f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"

    @field_validator("headline_count", mode="before")
    @classmethod
    def _clean_headline_count(cls, v: Any) -> int:
        return _clamp_int(v, 3, 1, 8)

    @field_validator("brief_count", mode="before")
    @classmethod
    def _clean_brief_count(cls, v: Any) -> int:
        return _clamp_int(v, 7, 0, 20)

    @field_validator("candidate_pool_limit", mode="before")
    @classmethod
    def _clean_candidate_pool_limit(cls, v: Any) -> int:
        return _clamp_int(v, 30, 4, 60)

    @field_validator("poll_interval_hours", mode="before")
    @classmethod
    def _clean_poll_interval(cls, v: Any) -> int:
        return _clamp_int(v, 4, 1, 24)

    @field_validator("lookback_hours", mode="before")
    @classmethod
    def _clean_lookback(cls, v: Any) -> int:
        return _clamp_int(v, 24, 6, 72)

    @field_validator("max_total_items_for_llm", mode="before")
    @classmethod
    def _clean_max_items(cls, v: Any) -> int:
        return _clamp_int(v, 60, 10, 150)

    @field_validator("timezone", mode="before")
    @classmethod
    def _clean_timezone(cls, v: Any) -> str:
        text = str(v).strip() if v is not None else ""
        if not text:
            return _DEFAULT_TIMEZONE
        try:
            ZoneInfo(text)
            return text
        except ZoneInfoNotFoundError:
            return _DEFAULT_TIMEZONE

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any] | None) -> NewswireConfig:
        if not raw:
            return cls()
        data = {k: raw[k] for k in cls.model_fields if k in raw}
        # Migrate legacy single-provider keys when the ordered list keys are absent/empty
        for legacy_key, list_key in (
            ("triage_provider_id", "triage_provider_ids"),
            ("editor_provider_id", "editor_provider_ids"),
        ):
            existing = data.get(list_key)
            has_entries = bool(
                existing.strip() if isinstance(existing, str) else _dedup_strings(existing)
            )
            if not has_entries and legacy_key in raw:
                legacy_val = str(raw.get(legacy_key) or "").strip()
                if legacy_val:
                    data[list_key] = [legacy_val]
        # Migrate legacy enabled_sources/proxied_sources/custom_sources if rss_sources is absent
        if "rss_sources" not in data and (
            "enabled_sources" in raw or "custom_sources" in raw or "proxied_sources" in raw
        ):
            legacy_enabled = (
                [s for s in _dedup_strings(raw["enabled_sources"]) if s in ALL_SOURCE_KEYS]
                if "enabled_sources" in raw
                else list(ALL_SOURCE_KEYS)
            )
            legacy_proxied = (
                set(_dedup_strings(raw["proxied_sources"]))
                if "proxied_sources" in raw
                else {"wccftech"}
            )
            migrated: list[str] = []
            for key in legacy_enabled:
                spec = SOURCES[key]
                suffix = "|proxy" if key in legacy_proxied else ""
                migrated.append(f"{spec.name}|{spec.url}{suffix}")
            for entry in _dedup_strings(raw.get("custom_sources")):
                migrated.append(entry)
            data["rss_sources"] = migrated
        return cls.model_validate(data)

    @property
    def tzinfo(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def total_briefing_items(self) -> int:
        return self.headline_count + self.brief_count

    @property
    def candidate_target_count(self) -> int:
        """Pass A over-fetch target: min(2 * (A + B), candidate_pool_limit)."""
        return max(1, min(2 * self.total_briefing_items, self.candidate_pool_limit))

    def parse_daily_push_hm(self) -> tuple[int, int] | None:
        if not self.daily_push_time:
            return None
        m = _TIME_RE.match(self.daily_push_time)
        if not m:
            return None
        return int(m.group(1)), int(m.group(2))

    def active_source_specs(self) -> list[SourceSpec]:
        """Parse and deduplicate all configured RSS sources (built-in or custom)."""
        seen: set[str] = set()
        specs: list[SourceSpec] = []
        for raw in self.rss_sources:
            spec = parse_custom_source_entry(raw)
            if spec is not None and spec.key not in seen:
                seen.add(spec.key)
                specs.append(spec)
        return specs

    def active_source_map(self) -> dict[str, SourceSpec]:
        return {spec.key: spec for spec in self.active_source_specs()}

    def active_source_keys(self) -> list[str]:
        return [spec.key for spec in self.active_source_specs()]

    @property
    def proxied_source_keys(self) -> list[str]:
        return [spec.key for spec in self.active_source_specs() if spec.use_proxy]

    def proxied_domains(self) -> tuple[str, ...]:
        """Hostnames of configured sources marked to use the proxy."""
        domains: list[str] = []
        for spec in self.active_source_specs():
            if not spec.use_proxy:
                continue
            host = (urlsplit(spec.url).hostname or "").strip().lower()
            if host.startswith("www."):
                host = host[4:]
            if host and host not in domains:
                domains.append(host)
        return tuple(domains)

    def should_use_proxy(self, source_key: str) -> bool:
        if not self.proxy_url:
            return False
        spec = self.active_source_map().get(source_key)
        return bool(spec and spec.use_proxy)

    @property
    def triage_provider_id(self) -> str:
        """Primary Pass A provider ID (first entry in triage_provider_ids)."""
        return self.triage_provider_ids[0] if self.triage_provider_ids else ""

    @property
    def editor_provider_id(self) -> str:
        """Primary Pass B provider ID (first entry in editor_provider_ids)."""
        return self.editor_provider_ids[0] if self.editor_provider_ids else ""

    def resolve_provider_chains(
        self, fallback_provider_id: str | None = None
    ) -> tuple[list[str], list[str]]:
        """Resolve ordered provider fallback chains for (Pass A, Pass B)."""
        fallback = (fallback_provider_id or "").strip()
        fallback_list = [fallback] if fallback else []
        triage = (
            list(self.triage_provider_ids)
            or list(self.editor_provider_ids)
            or list(fallback_list)
        )
        editor = (
            list(self.editor_provider_ids)
            or list(self.triage_provider_ids)
            or list(fallback_list)
        )
        return triage, editor

    def resolve_providers(
        self, fallback_provider_id: str | None = None
    ) -> tuple[str | None, str | None]:
        """Resolve primary (triage_provider_id, editor_provider_id) with mutual fallback."""
        triage_chain, editor_chain = self.resolve_provider_chains(fallback_provider_id)
        return (
            triage_chain[0] if triage_chain else None,
            editor_chain[0] if editor_chain else None,
        )
