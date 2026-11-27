"""Core Pydantic data contracts shared across all pipeline stages."""

from __future__ import annotations

from pydantic import BaseModel, Field

HARDWARE_CATEGORIES: tuple[str, ...] = (
    "GPU / 显卡",
    "CPU / 芯片",
    "存储与内存",
    "主板与装机",
    "外设与显示",
    "AI 与半导体行业",
)


class RawArticle(BaseModel):
    """Normalized RSS/Atom article parsed from XML before persistence."""

    source_key: str
    dedup_key: str
    canonical_url: str
    title: str
    author: str | None = None
    published_ts: int
    fetched_ts: int
    tags: list[str] = Field(default_factory=list)
    summary_text: str = ""
    content_text: str = ""
    cover_image_url: str | None = None
    is_paid: bool = False
    is_sponsored: bool = False


class StoredArticle(RawArticle):
    """Article persisted in SQLite with rule-filter metadata."""

    id: int
    filter_status: str = "passed_rule"
    filter_reason: str | None = None
    briefed_in_id: int | None = None


class SourceState(BaseModel):
    """Cached HTTP conditional-request & health telemetry for one feed source."""

    source_key: str
    etag: str | None = None
    last_modified: str | None = None
    last_poll_at: int | None = None
    last_success_at: int | None = None
    last_http_status: int | None = None
    last_entry_count: int = 0
    consecutive_failures: int = 0
    last_error: str | None = None


class SourcePollResult(BaseModel):
    """Outcome summary of polling a single RSS source."""

    source_key: str
    source_name: str
    ok: bool
    status_code: int | None = None
    not_modified: bool = False
    fetched_count: int = 0
    inserted_count: int = 0
    passed_count: int = 0
    filtered_count: int = 0
    elapsed_ms: float = 0.0
    used_proxy: bool = False
    error: str | None = None


class TriageCluster(BaseModel):
    """Single event cluster returned by Pass A (初筛模型)."""

    cluster_id: int
    topic: str = Field(min_length=1)
    category: str = "AI 与半导体行业"
    score: int = Field(default=5, ge=1, le=10)
    article_ids: list[int] = Field(min_length=1)
    reason: str = ""


class TriageResult(BaseModel):
    """Pass A (初筛模型) structured JSON output."""

    clusters: list[TriageCluster] = Field(default_factory=list)
    dropped_article_ids: list[int] = Field(default_factory=list)


class BriefingSource(BaseModel):
    """Source attribution link attached to a briefing item."""

    name: str
    url: str


class FusedCluster(BaseModel):
    """Multi-source fused candidate cluster prepared for Pass B (主编模型)."""

    cluster_id: int
    topic: str
    category: str
    score: int
    article_ids: list[int]
    primary_source: str
    published_ts: int
    fused_text: str
    cover_image: str | None = None
    sources: list[BriefingSource] = Field(default_factory=list)


class HeadlineItem(BaseModel):
    """Deep-dive headline item in the final briefing (A items)."""

    cluster_id: int
    category: str
    title: str
    summary: str
    key_specs: list[str] = Field(default_factory=list)
    cover_image: str | None = None
    sources: list[BriefingSource] = Field(default_factory=list)


class BriefItem(BaseModel):
    """Concise newsflash item in the final briefing (B items)."""

    cluster_id: int
    category: str
    title: str
    summary: str
    sources: list[BriefingSource] = Field(default_factory=list)


class BriefingDocument(BaseModel):
    """Final structured briefing produced by Pass B (主编模型).

    Also serves as the stable data contract for Stage 3 HTML/image rendering.
    """

    edition_date: str
    overview: str
    headlines: list[HeadlineItem] = Field(default_factory=list)
    briefs: list[BriefItem] = Field(default_factory=list)
    triage_model: str = ""
    editor_model: str = ""


class BriefingRecord(BaseModel):
    """Persisted briefing archive row."""

    id: int
    edition_date: str
    created_ts: int
    status: str
    scanned_count: int = 0
    passed_count: int = 0
    item_count: int = 0
    document: BriefingDocument
    rendered_path: str | None = None


class DeliverySummary(BaseModel):
    """Outcome summary of broadcasting a briefing to target sessions."""

    briefing_id: int
    total_targets: int = 0
    sent: int = 0
    skipped: int = 0
    failed: int = 0
    errors: dict[str, str] = Field(default_factory=dict)
