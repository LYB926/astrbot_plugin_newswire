"""Stage 3 light-theme HTML magazine-card template & Pillow cover-image base64 inliner.

Pure Python (zero astrbot runtime dependency): builds the Jinja2 template and
data payload consumed by AstrBot's ``self.html_render(tmpl, data, ...)``.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import logging
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from jinja2 import Environment, select_autoescape
from PIL import Image

from .config import NewswireConfig
from .fetcher import DEFAULT_HEADERS
from .models import BriefingDocument, BriefingRecord

logger = logging.getLogger(__name__)

# Bump when visual layout changes so cached briefing images regenerate cleanly.
TEMPLATE_VERSION = "v9-light-noto-gfonts"

_NOTO_FONT_CSS_ENDPOINTS: tuple[str, ...] = (
    "https://fonts.googleapis.com/css2",
    "https://fonts.loli.net/css2",
)
_FONT_FACE_BLOCK_RE = re.compile(r"@font-face\s*\{([^}]+)\}", re.IGNORECASE)
_FONT_WEIGHT_RE = re.compile(r"font-weight\s*:\s*(\d+)", re.IGNORECASE)
_FONT_URL_RE = re.compile(r"url\(\s*['\"]?(https://[^)'\"\s]+)['\"]?\s*\)", re.IGNORECASE)
_MAX_FONT_BYTES = 1024 * 1024
_MAX_SUBSET_CHARS = 650

FONT_SIZE_PRESETS: dict[str, dict[str, str]] = {
    "small": {
        "brand": "34px",
        "date": "19px",
        "overview": "17px",
        "overview_label": "14px",
        "section": "18px",
        "headline_title": "23px",
        "headline_body": "17px",
        "pill": "13.5px",
        "spec": "13.5px",
        "brief_title": "18px",
        "brief_body": "16.5px",
        "meta": "13.5px",
    },
    "medium": {
        "brand": "38px",
        "date": "21px",
        "overview": "19.5px",
        "overview_label": "16px",
        "section": "20px",
        "headline_title": "26px",
        "headline_body": "19.5px",
        "pill": "15px",
        "spec": "15px",
        "brief_title": "20.5px",
        "brief_body": "18.5px",
        "meta": "15px",
    },
    "large": {
        "brand": "42px",
        "date": "23px",
        "overview": "22px",
        "overview_label": "18px",
        "section": "22px",
        "headline_title": "29px",
        "headline_body": "22px",
        "pill": "16.5px",
        "spec": "16.5px",
        "brief_title": "23px",
        "brief_body": "21px",
        "meta": "16px",
    },
}

# Override AstrBot's default JPEG quality=40 for sharp CJK typography and crisp photos.
HTML_RENDER_OPTIONS: dict[str, Any] = {
    "full_page": True,
    "type": "jpeg",
    "quality": 90,
}

_MAX_IMAGE_BYTES = 8 * 1024 * 1024
_DEFAULT_COVER_MAX_WIDTH = 720
_DEFAULT_COVER_QUALITY = 78

_SOURCE_DOMAIN_HINTS: dict[str, tuple[str, ...]] = {
    "wccftech": ("wccftech.com",),
    "tomshardware": ("tomshardware.com", "futurecdn.net"),
    "techpowerup": ("techpowerup.com",),
    "kitguru": ("kitguru.net",),
    "guru3d": ("guru3d.com",),
}

_CATEGORY_STYLES: dict[str, dict[str, str]] = {
    "GPU / 显卡": {
        "accent": "#0E7490",
        "bg": "#ECFEFF",
        "border": "#A5F3FC",
        "cover_bg": "rgba(236, 254, 255, 0.94)",
    },
    "CPU / 芯片": {
        "accent": "#1D4ED8",
        "bg": "#EFF6FF",
        "border": "#BFDBFE",
        "cover_bg": "rgba(239, 246, 255, 0.94)",
    },
    "存储与内存": {
        "accent": "#B45309",
        "bg": "#FFFBEB",
        "border": "#FDE68A",
        "cover_bg": "rgba(255, 251, 235, 0.94)",
    },
    "主板与装机": {
        "accent": "#6D28D9",
        "bg": "#F5F3FF",
        "border": "#DDD6FE",
        "cover_bg": "rgba(245, 243, 255, 0.94)",
    },
    "外设与显示": {
        "accent": "#BE123C",
        "bg": "#FFF1F2",
        "border": "#FECDD3",
        "cover_bg": "rgba(255, 241, 242, 0.94)",
    },
    "AI 与半导体行业": {
        "accent": "#047857",
        "bg": "#ECFDF5",
        "border": "#A7F3D0",
        "cover_bg": "rgba(236, 253, 245, 0.94)",
    },
}
_DEFAULT_CATEGORY_STYLE: dict[str, str] = {
    "accent": "#475569",
    "bg": "#F1F5F9",
    "border": "#CBD5E1",
    "cover_bg": "rgba(248, 250, 252, 0.94)",
}
_CATEGORY_PALETTE: tuple[dict[str, str], ...] = tuple(_CATEGORY_STYLES.values())

BRIEFING_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<style>
{{ inline_font_css | safe }}
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body {
    background: #F1F5F9;
    color: #0F172A;
    font-family: "Noto Sans SC", "Noto Sans CJK SC", "Source Han Sans SC", "PingFang SC", "Microsoft YaHei", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    font-weight: 400;
    -webkit-font-smoothing: antialiased;
    width: 760px;
  }
  .page {
    width: 760px;
    padding: 24px 24px 28px;
    background: #F1F5F9;
  }
  .sheet {
    background: #FFFFFF;
    border: 1px solid #DCE3EE;
    border-radius: 18px;
    overflow: hidden;
    box-shadow: 0 10px 30px rgba(15, 23, 42, 0.07);
  }
  .top-stripe {
    height: 4px;
    background: linear-gradient(90deg, #0284C7 0%, #2563EB 52%, #D97706 100%);
  }
  .masthead {
    padding: 24px 28px 20px;
    border-bottom: 1px solid #E8EEF5;
    background: linear-gradient(180deg, #FAFBFD 0%, #FFFFFF 100%);
  }
  .masthead-row {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 16px;
  }
  .brand-title {
    font-size: {{ fs.brand }};
    font-weight: 700;
    letter-spacing: 0.6px;
    color: #0F172A;
    line-height: 1.2;
  }
  .edition-date {
    font-family: ui-monospace, "SFMono-Regular", Menlo, Consolas, "Noto Sans SC", monospace;
    font-size: {{ fs.date }};
    font-weight: 700;
    color: #475569;
    letter-spacing: 0.4px;
    flex-shrink: 0;
  }
  .overview-box {
    margin-top: 14px;
    padding: 12px 16px;
    border-radius: 10px;
    background: #F0F7FF;
    border: 1px solid #D6E8FF;
    border-left: 4px solid #0284C7;
    font-size: {{ fs.overview }};
    line-height: 1.46;
    color: #1E293B;
  }
  .overview-label {
    font-size: {{ fs.overview_label }};
    font-weight: 700;
    letter-spacing: 0.5px;
    color: #0369A1;
    margin-right: 8px;
  }

  .section {
    padding: 22px 28px 6px;
  }
  .section-head {
    display: flex;
    align-items: center;
    margin-bottom: 14px;
  }
  .section-title {
    display: flex;
    align-items: center;
    gap: 9px;
    font-size: {{ fs.section }};
    font-weight: 700;
    letter-spacing: 0.8px;
    color: #0F172A;
  }
  .section-dot {
    width: 9px;
    height: 9px;
    border-radius: 50%;
    background: #0284C7;
  }
  .section-dot.amber {
    background: #D97706;
  }

  .headline-card {
    background: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 14px;
    overflow: hidden;
    margin-bottom: 18px;
    box-shadow: 0 2px 8px rgba(15, 23, 42, 0.04);
  }
  .cover-wrap {
    position: relative;
    width: 100%;
    height: 236px;
    background: #E2E8F0;
    overflow: hidden;
  }
  .cover-img {
    width: 100%;
    height: 100%;
    object-fit: cover;
    display: block;
  }
  .cover-scrim {
    position: absolute;
    inset: 0;
    background: linear-gradient(180deg, rgba(15, 23, 42, 0.00) 46%, rgba(15, 23, 42, 0.58) 100%);
  }
  .cover-badges {
    position: absolute;
    left: 16px;
    right: 16px;
    bottom: 12px;
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .headline-body {
    padding: 18px 20px 20px;
  }
  .headline-top-row {
    display: flex;
    align-items: center;
    gap: 8px;
    margin-bottom: 10px;
  }
  .rank-pill {
    font-family: ui-monospace, "SFMono-Regular", Menlo, Consolas, "Noto Sans SC", monospace;
    font-size: {{ fs.pill }};
    font-weight: 700;
    color: #FFFFFF;
    background: #0F172A;
    padding: 3px 9px;
    border-radius: 6px;
    letter-spacing: 0.5px;
  }
  .cat-pill {
    font-size: {{ fs.pill }};
    font-weight: 700;
    padding: 3px 11px;
    border-radius: 999px;
    border: 1px solid transparent;
    line-height: 1.28;
  }
  .headline-title {
    font-size: {{ fs.headline_title }};
    font-weight: 700;
    color: #0F172A;
    line-height: 1.28;
    margin-bottom: 8px;
  }
  .headline-summary {
    font-size: {{ fs.headline_body }};
    line-height: 1.46;
    color: #334155;
  }
  .spec-row {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    margin-top: 12px;
  }
  .spec-chip {
    font-family: "Noto Sans SC", ui-monospace, "SFMono-Regular", Menlo, Consolas, sans-serif;
    font-size: {{ fs.spec }};
    font-weight: 700;
    color: #334155;
    background: #F1F5F9;
    border: 1px solid #CBD5E1;
    padding: 4px 10px;
    border-radius: 6px;
  }
  .source-row {
    margin-top: 14px;
    padding-top: 11px;
    border-top: 1px dashed #E2E8F0;
    font-size: {{ fs.meta }};
    color: #64748B;
    display: flex;
    justify-content: space-between;
    align-items: center;
  }

  .briefs-list {
    display: flex;
    flex-direction: column;
    gap: 12px;
    padding-bottom: 20px;
  }
  .brief-item {
    background: #F8FAFC;
    border: 1px solid #E2E8F0;
    border-left-width: 4px;
    border-radius: 10px;
    padding: 12px 16px;
  }
  .brief-head {
    display: flex;
    align-items: center;
    gap: 8px;
    margin-bottom: 4px;
    flex-wrap: wrap;
  }
  .brief-idx {
    font-family: ui-monospace, "SFMono-Regular", Menlo, Consolas, "Noto Sans SC", monospace;
    font-size: {{ fs.pill }};
    font-weight: 700;
    color: #94A3B8;
  }
  .brief-title {
    font-size: {{ fs.brief_title }};
    font-weight: 700;
    color: #0F172A;
    line-height: 1.28;
  }
  .brief-summary {
    font-size: {{ fs.brief_body }};
    line-height: 1.44;
    color: #334155;
    margin-top: 2px;
  }
  .brief-source {
    color: #64748B;
    font-size: {{ fs.meta }};
    margin-left: 6px;
  }

  .footer {
    padding: 15px 28px 17px;
    background: #F8FAFC;
    border-top: 1px solid #E8EEF5;
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 8px 12px;
    font-size: 13px;
    color: #64748B;
  }
  .footer-mono {
    font-family: "Noto Sans SC", ui-monospace, "SFMono-Regular", Menlo, Consolas, sans-serif;
    font-size: 12.5px;
    color: #64748B;
  }
</style>
</head>
<body>
  <div class="page">
    <div class="sheet">
      <div class="top-stripe"></div>

      <header class="masthead">
        <div class="masthead-row">
          <div class="brand-title">{{ briefing_title }}</div>
          <div class="edition-date">{{ edition_date }}</div>
        </div>
        {% if overview %}
        <div class="overview-box">
          <span class="overview-label">今日主线</span>{{ overview }}
        </div>
        {% endif %}
      </header>

      {% if headlines %}
      <section class="section">
        <div class="section-head">
          <div class="section-title"><span class="section-dot"></span>重点头条</div>
        </div>

        {% for item in headlines %}
        <article class="headline-card">
          {% if item.cover_data_uri %}
          <div class="cover-wrap">
            <img class="cover-img" src="{{ item.cover_data_uri }}" alt="" />
            <div class="cover-scrim"></div>
            <div class="cover-badges">
              <span class="rank-pill">{{ item.rank }}</span>
              <span class="cat-pill" style="color: {{ item.cat_accent }}; background: {{ item.cat_cover_bg }}; border-color: {{ item.cat_border }};">{{ item.category }}</span>
            </div>
          </div>
          {% endif %}
          <div class="headline-body">
            {% if not item.cover_data_uri %}
            <div class="headline-top-row">
              <span class="rank-pill">{{ item.rank }}</span>
              <span class="cat-pill" style="color: {{ item.cat_accent }}; background: {{ item.cat_bg }}; border-color: {{ item.cat_border }};">{{ item.category }}</span>
            </div>
            {% endif %}
            <h2 class="headline-title">{{ item.title }}</h2>
            <p class="headline-summary">{{ item.summary }}</p>
            {% if item.key_specs %}
            <div class="spec-row">
              {% for spec in item.key_specs %}
              <span class="spec-chip">{{ spec }}</span>
              {% endfor %}
            </div>
            {% endif %}
            {% if item.source_names %}
            <div class="source-row">
              <span>信源：{{ item.source_names }}</span>
            </div>
            {% endif %}
          </div>
        </article>
        {% endfor %}
      </section>
      {% endif %}

      {% if briefs %}
      <section class="section">
        <div class="section-head">
          <div class="section-title"><span class="section-dot amber"></span>精炼快讯</div>
        </div>

        <div class="briefs-list">
          {% for item in briefs %}
          <article class="brief-item" style="border-left-color: {{ item.cat_accent }};">
            <div class="brief-head">
              <span class="brief-idx">{{ item.rank }}</span>
              <span class="cat-pill" style="color: {{ item.cat_accent }}; background: {{ item.cat_bg }}; border-color: {{ item.cat_border }};">{{ item.category }}</span>
              <span class="brief-title">{{ item.title }}</span>
            </div>
            <p class="brief-summary">
              {{ item.summary }}
              {% if item.source_names %}<span class="brief-source">[{{ item.source_names }}]</span>{% endif %}
            </p>
          </article>
          {% endfor %}
        </div>
      </section>
      {% endif %}

      <footer class="footer">
        <div>扫描 {{ scanned_count }} 条 · 规则过检 {{ passed_count }} 条 · 入选 {{ item_count }} 条</div>
        <div class="footer-mono">{{ footer_models }}</div>
      </footer>
    </div>
  </div>
</body>
</html>
"""

_JINJA_ENV = Environment(autoescape=select_autoescape(["html", "xml"]))


def render_cache_signature(
    briefing_title: str = "RSS新闻专线",
    font_size: str = "large",
) -> str:
    """Short deterministic signature for cache filenames (invalidates on theme/title/font change)."""
    title = briefing_title.strip() or "RSS新闻专线"
    size_key = font_size if font_size in FONT_SIZE_PRESETS else "large"
    digest = hashlib.sha256(f"{TEMPLATE_VERSION}:{title}:{size_key}".encode()).hexdigest()
    return digest[:8]


def _category_style(category: str) -> dict[str, str]:
    clean = category.strip()
    if not clean:
        return _DEFAULT_CATEGORY_STYLE
    if clean in _CATEGORY_STYLES:
        return _CATEGORY_STYLES[clean]
    idx = hashlib.sha256(clean.encode("utf-8")).digest()[0] % len(_CATEGORY_PALETTE)
    return _CATEGORY_PALETTE[idx]


def _short_model_label(provider_id: str) -> str:
    text = (provider_id or "").strip()
    if not text:
        return "default"
    return text.rsplit("/", 1)[-1]


def _url_prefers_proxy(url: str, config: NewswireConfig) -> bool:
    if not config.proxy_url:
        return False
    host = (urlsplit(url).hostname or "").lower()
    for src_key in config.proxied_source_keys:
        domains = _SOURCE_DOMAIN_HINTS.get(src_key, ())
        if any(host == d or host.endswith(f".{d}") for d in domains):
            return True
    for domain in config.proxied_domains():
        if host == domain or host.endswith(f".{domain}"):
            return True
    return False


def compress_image_to_data_uri(
    raw_bytes: bytes,
    *,
    max_width: int = _DEFAULT_COVER_MAX_WIDTH,
    quality: int = _DEFAULT_COVER_QUALITY,
) -> str | None:
    """Decode image bytes with Pillow, downscale, and encode as compact JPEG data URI."""
    if not raw_bytes or len(raw_bytes) > _MAX_IMAGE_BYTES:
        return None
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                rgba = img.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[-1])
                rgb = bg
            else:
                rgb = img.convert("RGB")

            if rgb.width > max_width and rgb.width > 0:
                ratio = max_width / float(rgb.width)
                new_h = max(1, int(round(rgb.height * ratio)))
                rgb = rgb.resize((max_width, new_h), Image.Resampling.LANCZOS)

            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=quality, optimize=True)
            encoded = base64.b64encode(buf.getvalue()).decode("ascii")
            return f"data:image/jpeg;base64,{encoded}"
    except Exception as exc:
        logger.warning("[newswire] 封面图压缩失败，将跳过该头图: %s", exc)
        return None


async def _download_bytes(client: httpx.AsyncClient, url: str) -> bytes | None:
    try:
        resp = await client.get(url)
        if resp.status_code != 200:
            return None
        content_type = resp.headers.get("content-type", "").lower()
        if (
            content_type
            and not content_type.startswith("image/")
            and "octet-stream" not in content_type
        ):
            return None
        if len(resp.content) > _MAX_IMAGE_BYTES:
            return None
        return resp.content
    except Exception:
        return None


async def inline_cover_images(
    doc: BriefingDocument,
    config: NewswireConfig,
    *,
    timeout: float = 12.0,
    max_width: int = _DEFAULT_COVER_MAX_WIDTH,
    quality: int = _DEFAULT_COVER_QUALITY,
    direct_client: httpx.AsyncClient | None = None,
    proxy_client: httpx.AsyncClient | None = None,
) -> dict[int, str]:
    """Fetch headline cover images concurrently and return {cluster_id: data_uri}."""
    targets = [
        (h.cluster_id, h.cover_image.strip())
        for h in doc.headlines
        if h.cover_image and h.cover_image.strip().startswith(("http://", "https://"))
    ]
    if not targets:
        return {}

    img_headers = {
        "User-Agent": DEFAULT_HEADERS["User-Agent"],
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    }

    own_direct = direct_client is None
    own_proxy = proxy_client is None and bool(config.proxy_url)

    d_client = direct_client or httpx.AsyncClient(
        headers=img_headers,
        timeout=timeout,
        follow_redirects=True,
        trust_env=False,
    )
    p_client = proxy_client or (
        httpx.AsyncClient(
            headers=img_headers,
            timeout=timeout,
            follow_redirects=True,
            trust_env=False,
            proxy=config.proxy_url,
        )
        if own_proxy
        else None
    )

    async def _fetch_one(cid: int, url: str) -> tuple[int, str | None]:
        prefer_proxy = _url_prefers_proxy(url, config) and p_client is not None
        first_client = p_client if prefer_proxy else d_client
        second_client = d_client if prefer_proxy else p_client

        raw = await _download_bytes(first_client, url) if first_client is not None else None
        if raw is None and second_client is not None:
            raw = await _download_bytes(second_client, url)
        if raw is None:
            logger.warning("[newswire] 封面图下载失败，将使用纯排版卡片: %s", url)
            return cid, None
        data_uri = compress_image_to_data_uri(raw, max_width=max_width, quality=quality)
        return cid, data_uri

    try:
        pairs = await asyncio.gather(*(_fetch_one(cid, url) for cid, url in targets))
        return {cid: uri for cid, uri in pairs if uri}
    finally:
        if own_direct:
            await d_client.aclose()
        if own_proxy and p_client is not None:
            await p_client.aclose()


def is_valid_image_file(path: Path | str) -> bool:
    """Verify that a local file exists and is a decodable image (rejects JSON errors saved as .jpg)."""
    p = Path(path)
    if not p.is_file():
        return False
    try:
        if p.stat().st_size < 12:
            return False
        with Image.open(p) as img:
            img.verify()
        return True
    except Exception:
        return False


def collect_briefing_characters(
    record: BriefingRecord,
    *,
    briefing_title: str = "RSS新闻专线",
) -> str:
    """Collect deduplicated characters rendered in a briefing for dynamic WOFF2 font subsetting."""
    doc = record.document
    chunks: list[str] = [
        "今日主线重点头条精炼快讯信源：扫描条规则过检入选初筛主编·0123456789-[]() ",
        briefing_title or "RSS新闻专线",
        doc.edition_date,
        doc.overview,
        doc.triage_model,
        doc.editor_model,
    ]
    for item in doc.headlines:
        chunks.extend([item.category, item.title, item.summary, *item.key_specs])
        chunks.extend(s.name for s in item.sources if s.name)
    for item in doc.briefs:
        chunks.extend([item.category, item.title, item.summary])
        chunks.extend(s.name for s in item.sources if s.name)

    unique = sorted({ch for ch in "".join(chunks) if ch not in ("\r", "\n", "\t")})
    return "".join(unique[:_MAX_SUBSET_CHARS])


async def _fetch_noto_subset_from_endpoint(
    http: httpx.AsyncClient,
    endpoint: str,
    subset: str,
) -> str:
    """Fetch and base64-inline valid WOFF2 Noto Sans SC rules from one CSS2 endpoint."""
    css_url = (
        f"{endpoint}?family=Noto+Sans+SC:wght@400;700"
        f"&display=block&text={quote(subset, safe='')}"
    )
    resp = await http.get(css_url)
    if resp.status_code != 200 or not resp.text:
        logger.warning("[newswire] 获取 Noto Sans SC 子集字体失败 (%s): HTTP %s", endpoint, resp.status_code)
        return ""

    # Group weights by font URL so variable fonts (same URL for 400 & 700) are only downloaded
    # and base64-inlined once with a weight range (halving HTML payload size).
    url_to_weights: dict[str, list[int]] = {}
    seen_weights: set[int] = set()
    for block in _FONT_FACE_BLOCK_RE.findall(resp.text):
        w_match = _FONT_WEIGHT_RE.search(block)
        u_match = _FONT_URL_RE.search(block)
        if not w_match or not u_match:
            continue
        weight = int(w_match.group(1))
        if weight in seen_weights:
            continue
        seen_weights.add(weight)
        url_to_weights.setdefault(u_match.group(1), []).append(weight)

    if not url_to_weights:
        return ""

    async def _download_woff2(url: str, weights: list[int]) -> str | None:
        try:
            fresp = await http.get(url)
            if fresp.status_code != 200:
                return None
            raw = fresp.content
            if not raw or len(raw) > _MAX_FONT_BYTES or raw[:4] != b"wOF2":
                return None
            b64 = base64.b64encode(raw).decode("ascii")
            ordered = sorted(weights)
            weight_decl = f"{ordered[0]} {ordered[-1]}" if len(ordered) > 1 else str(ordered[0])
            return (
                "@font-face {\n"
                "  font-family: 'Noto Sans SC';\n"
                "  font-style: normal;\n"
                f"  font-weight: {weight_decl};\n"
                "  font-display: block;\n"
                f"  src: url(data:font/woff2;base64,{b64}) format('woff2');\n"
                "}"
            )
        except Exception:
            return None

    rules = await asyncio.gather(
        *(_download_woff2(url, weights) for url, weights in url_to_weights.items())
    )
    return "\n".join(r for r in rules if r)


async def inline_noto_font_css(
    record: BriefingRecord,
    *,
    briefing_title: str = "RSS新闻专线",
    proxy_url: str = "",
    timeout: float = 10.0,
    client: httpx.AsyncClient | None = None,
    proxy_client: httpx.AsyncClient | None = None,
) -> str:
    """Fetch a compact character-subsetted Noto Sans SC (400 & 700) and inline it as base64 WOFF2.

    Tries Google Fonts directly first, then via ``proxy_url`` if configured, and finally falls back
    to the ``fonts.loli.net`` mirror. Rejects non-WOFF2 payloads (e.g. broken mirror stubs).
    Returns an empty string on failure so rendering degrades gracefully to system fonts.
    """
    subset = collect_briefing_characters(record, briefing_title=briefing_title)
    if not subset:
        return ""

    font_headers = {
        "User-Agent": DEFAULT_HEADERS["User-Agent"],
        "Accept": "text/css,*/*;q=0.1",
    }
    own_direct = client is None
    direct_http = client or httpx.AsyncClient(
        headers=font_headers,
        timeout=timeout,
        follow_redirects=True,
        trust_env=False,
    )
    own_proxy = proxy_client is None and bool(proxy_url.strip())
    proxy_http = proxy_client
    if own_proxy:
        proxy_http = httpx.AsyncClient(
            headers=font_headers,
            timeout=timeout,
            proxy=proxy_url.strip(),
            follow_redirects=True,
            trust_env=False,
        )

    attempts: list[tuple[str, httpx.AsyncClient, str]] = [
        ("google-direct", direct_http, _NOTO_FONT_CSS_ENDPOINTS[0]),
    ]
    if proxy_http is not None:
        attempts.append(("google-proxy", proxy_http, _NOTO_FONT_CSS_ENDPOINTS[0]))
    for mirror_endpoint in _NOTO_FONT_CSS_ENDPOINTS[1:]:
        attempts.append(("mirror-direct", direct_http, mirror_endpoint))

    try:
        for label, http, endpoint in attempts:
            try:
                css = await _fetch_noto_subset_from_endpoint(http, endpoint, subset)
                if css:
                    return css
            except Exception as exc:
                logger.warning("[newswire] 内联 Noto Sans SC 失败 (%s): %s", label, exc)
        return ""
    finally:
        if own_direct:
            await direct_http.aclose()
        if own_proxy and proxy_http is not None:
            await proxy_http.aclose()


def build_render_context(
    record: BriefingRecord,
    cover_data_uris: dict[int, str] | None = None,
    *,
    briefing_title: str = "RSS新闻专线",
    font_size: str = "large",
    inline_font_css: str = "",
) -> dict[str, Any]:
    """Build the Jinja2 template context dictionary for ``self.html_render``."""
    doc = record.document
    covers = cover_data_uris or {}
    title = briefing_title.strip() or "RSS新闻专线"
    fs = FONT_SIZE_PRESETS.get(font_size, FONT_SIZE_PRESETS["large"])

    headlines_ctx: list[dict[str, Any]] = []
    for idx, item in enumerate(doc.headlines, 1):
        style = _category_style(item.category)
        source_names = " · ".join(dict.fromkeys(s.name for s in item.sources if s.name))
        headlines_ctx.append(
            {
                "rank": f"{idx:02d}",
                "category": item.category,
                "cat_accent": style["accent"],
                "cat_bg": style["bg"],
                "cat_border": style["border"],
                "cat_cover_bg": style["cover_bg"],
                "title": item.title,
                "summary": item.summary,
                "key_specs": item.key_specs,
                "cover_data_uri": covers.get(item.cluster_id, ""),
                "source_names": source_names,
            }
        )

    briefs_ctx: list[dict[str, Any]] = []
    for idx, item in enumerate(doc.briefs, 1):
        style = _category_style(item.category)
        source_names = " · ".join(dict.fromkeys(s.name for s in item.sources if s.name))
        briefs_ctx.append(
            {
                "rank": f"{idx:02d}",
                "category": item.category,
                "cat_accent": style["accent"],
                "cat_bg": style["bg"],
                "cat_border": style["border"],
                "title": item.title,
                "summary": item.summary,
                "source_names": source_names,
            }
        )

    triage_short = _short_model_label(doc.triage_model)
    editor_short = _short_model_label(doc.editor_model)
    footer_models = f"初筛 {triage_short} · 主编 {editor_short}"

    return {
        "briefing_title": title,
        "fs": fs,
        "inline_font_css": inline_font_css,
        "edition_date": doc.edition_date,
        "overview": doc.overview,
        "headlines": headlines_ctx,
        "briefs": briefs_ctx,
        "scanned_count": record.scanned_count,
        "passed_count": record.passed_count,
        "item_count": record.item_count,
        "footer_models": footer_models,
    }


def render_briefing_html(
    record: BriefingRecord,
    cover_data_uris: dict[int, str] | None = None,
    *,
    briefing_title: str = "RSS新闻专线",
    font_size: str = "large",
    inline_font_css: str = "",
) -> str:
    """Render the magazine card HTML locally (useful for offline tests and previews)."""
    tmpl = _JINJA_ENV.from_string(BRIEFING_HTML_TEMPLATE)
    return tmpl.render(
        **build_render_context(
            record,
            cover_data_uris,
            briefing_title=briefing_title,
            font_size=font_size,
            inline_font_css=inline_font_css,
        )
    )
