"""Deterministic per-source rule pre-filtering to cut deals/gaming noise before LLM."""

from __future__ import annotations

import re

from .models import RawArticle

_DEAL_TITLE_RE = re.compile(
    r"("
    r"\bblack\s+friday\b|"
    r"\bcyber\s+monday\b|"
    r"\bprime\s+day\b|"
    r"\bbest\b.{0,40}\bdeals?\b|"
    r"\bdeals?\s+start\s+at\b|"
    r"\bdrops?\s+to\s+[£$€]\d|"
    r"\bdown\s+to\s+[£$€]\d|"
    r"\bis\s+[£$€]\d[\d,.]*\s+off\b|"
    r"\bsave\s+[£$€]\d|"
    r"\bcuts?\s+[£$€]\d[\d,.]*\s+off\b|"
    r"\b[£$€]\d[\d,.]*\s+off\b|"
    r"\ball-time\s+low\b|"
    r"\brecord[- ]low\s+price\b|"
    r"\blowest\s+price\s+ever\b|"
    r"\bon\s+sale\s+for\s+[£$€]\d"
    r")",
    re.IGNORECASE,
)

_TH_DEAL_URL_RE = re.compile(r"/(best-[a-z0-9-]+|deals)(/|$)", re.IGNORECASE)
_VIEW_DEAL_RE = re.compile(r"\bview\s+deal\b", re.IGNORECASE)

_TPU_PROMO_TITLE_RE = re.compile(
    r"("
    r"\bblack\s+friday\b|"
    r"\bcyber\s+monday\b|"
    r"\bprime\s+day\b|"
    r"\bdeals?\s+start\s+at\b|"
    r"\bsave\s+[£$€]\d|"
    r"\bkickstarter\b|"
    r"\bwater\s+filter\b|"
    r"\bro\s+system\b|"
    r"\brobot\s+vacuum\b|"
    r"\bair\s+purifier\b"
    r")",
    re.IGNORECASE,
)

_WCCF_HARDWARE_TAGS = frozenset(
    {
        "hardware",
        "gpus",
        "cpus",
        "ai",
        "industry",
        "monitors",
        "memory",
        "storage",
        "motherboards",
        "semiconductors",
    }
)

_KITGURU_HARDWARE_TAGS = frozenset(
    {
        "pc hardware",
        "hardware",
        "graphics",
        "gpu",
        "gpus",
        "cooling",
        "cases",
        "motherboards",
        "memory",
        "storage",
        "cpus",
        "cpu",
        "monitors",
        "power supplies",
        "peripherals",
        "laptops",
        "systems",
        "networking",
        "audio",
        "ssd",
        "nas",
    }
)

_HARDWARE_TITLE_KEYWORD_RE = re.compile(
    r"\b("
    r"rtx|gtx|rx\s*\d{3,4}|radeon|geforce|rdna|cdna|cuda|blackwell|rubin|"
    r"ryzen|threadripper|epyc|zen\s*[456]|core\s+ultra|xeon|arrow\s+lake|panther\s+lake|"
    r"arc\s+[ab]\d|dlss|fsr|xess|nvme|pcie|ddr[456]|gddr\d|hbm\d|ssd|hdd|"
    r"motherboard|chipset|am5|lga\s*\d+|gpu|cpu|apu|npu|ram|psu|aio|cooler|"
    r"chassis|monitor|oled|mini-led|tsmc|nvidia|amd|intel|micron|sk\s*hynix|"
    r"samsung\s*foundry|asus|msi|gigabyte|asrock|corsair|noctua|seasonic|"
    r"lian\s*li|fractal|thermaltake|cooler\s*master|kioxia|crucial|kingston|"
    r"qualcomm|snapdragon|apple\s+m[1-9]|linux\s+\d|driver|bios|uefi|firmware|"
    r"handheld|steam\s+deck|rog\s+ally|switch\s+2"
    r")\b",
    re.IGNORECASE,
)


def evaluate_article(article: RawArticle) -> tuple[str, str | None]:
    """Return ('passed_rule', None) or ('filtered_rule', reason)."""
    src = article.source_key
    lower_tags = {t.strip().lower() for t in article.tags if t.strip()}
    title = article.title

    if src == "tomshardware":
        if article.is_paid:
            return "filtered_rule", "tomshardware:paid"
        if article.is_sponsored:
            return "filtered_rule", "tomshardware:sponsored"
        if "gift guides and seasonal sales" in lower_tags or "deals" in lower_tags:
            return "filtered_rule", "tomshardware:deal_tag"
        if _TH_DEAL_URL_RE.search(article.canonical_url):
            return "filtered_rule", "tomshardware:deal_url"
        if _DEAL_TITLE_RE.search(title):
            return "filtered_rule", "tomshardware:deal_title"
        if len(_VIEW_DEAL_RE.findall(article.content_text)) >= 2:
            return "filtered_rule", "tomshardware:view_deal_affiliate"
        return "passed_rule", None

    if src == "wccftech":
        if "deals" in lower_tags:
            return "filtered_rule", "wccftech:deals_tag"
        if _DEAL_TITLE_RE.search(title):
            return "filtered_rule", "wccftech:deal_title"
        if "gaming" in lower_tags and not (lower_tags & _WCCF_HARDWARE_TAGS):
            if not _HARDWARE_TITLE_KEYWORD_RE.search(title):
                return "filtered_rule", "wccftech:non_hardware_gaming"
        return "passed_rule", None

    if src == "kitguru":
        if _DEAL_TITLE_RE.search(title):
            return "filtered_rule", "kitguru:deal_title"
        is_gaming = bool(lower_tags & {"software & gaming", "gaming", "games"})
        has_hw_tag = bool(lower_tags & _KITGURU_HARDWARE_TAGS)
        if is_gaming and not has_hw_tag and not _HARDWARE_TITLE_KEYWORD_RE.search(title):
            return "filtered_rule", "kitguru:pure_gaming"
        return "passed_rule", None

    if src == "techpowerup":
        if _TPU_PROMO_TITLE_RE.search(title):
            return "filtered_rule", "techpowerup:promo_title"
        return "passed_rule", None

    if src == "guru3d":
        if _DEAL_TITLE_RE.search(title):
            return "filtered_rule", "guru3d:promo_title"
        return "passed_rule", None

    # Custom / unknown sources: apply gentle universal paywall/deal guards
    if article.is_paid:
        return "filtered_rule", f"{src}:paid"
    if article.is_sponsored:
        return "filtered_rule", f"{src}:sponsored"
    if _DEAL_TITLE_RE.search(title):
        return "filtered_rule", f"{src}:deal_title"
    return "passed_rule", None
