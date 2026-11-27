"""Core business logic for astrbot_plugin_newswire (runtime-independent)."""

from .config import NewswireConfig
from .models import (
    BriefingDocument,
    BriefingRecord,
    BriefingSource,
    BriefItem,
    DeliverySummary,
    FusedCluster,
    HeadlineItem,
    RawArticle,
    SourcePollResult,
    StoredArticle,
    TriageCluster,
    TriageResult,
)
from .sources import ALL_SOURCE_KEYS, SOURCES, SourceSpec

__all__ = [
    "ALL_SOURCE_KEYS",
    "BriefItem",
    "BriefingDocument",
    "BriefingRecord",
    "BriefingSource",
    "DeliverySummary",
    "FusedCluster",
    "HeadlineItem",
    "NewswireConfig",
    "RawArticle",
    "SOURCES",
    "SourcePollResult",
    "SourceSpec",
    "StoredArticle",
    "TriageCluster",
    "TriageResult",
]
