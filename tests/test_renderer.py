"""Offline unit tests for Stage 3 magazine HTML renderer & cover image inliner."""

from __future__ import annotations

import base64
import io
from pathlib import Path

import httpx
import pytest
from PIL import Image

from newswire.config import NewswireConfig
from newswire.models import (
    BriefingDocument,
    BriefingRecord,
    BriefingSource,
    BriefItem,
    HeadlineItem,
)
from newswire.renderer import (
    build_render_context,
    compress_image_to_data_uri,
    inline_cover_images,
    inline_noto_font_css,
    is_valid_image_file,
    render_briefing_html,
)


def _make_png_bytes(width: int = 1200, height: int = 675, mode: str = "RGBA") -> bytes:
    color = (34, 211, 238, 200) if mode == "RGBA" else (34, 211, 238)
    img = Image.new(mode, (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_compress_image_to_data_uri_downscales_and_handles_rgba() -> None:
    raw = _make_png_bytes(1600, 900, mode="RGBA")
    uri = compress_image_to_data_uri(raw, max_width=720, quality=78)
    assert uri is not None
    assert uri.startswith("data:image/jpeg;base64,")

    decoded = base64.b64decode(uri.split(",", 1)[1])
    with Image.open(io.BytesIO(decoded)) as out:
        assert out.format == "JPEG"
        assert out.mode == "RGB"
        assert out.width == 720
        assert out.height == 405

    assert compress_image_to_data_uri(b"not an image") is None
    assert compress_image_to_data_uri(b"") is None


@pytest.mark.asyncio
async def test_inline_cover_images_proxy_routing_and_graceful_failure() -> None:
    png_bytes = _make_png_bytes(800, 450, mode="RGB")
    direct_hits: list[str] = []
    proxy_hits: list[str] = []

    def direct_handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        direct_hits.append(url)
        if "futurecdn.net" in url:
            return httpx.Response(200, content=png_bytes, headers={"content-type": "image/png"})
        return httpx.Response(404)

    def proxy_handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        proxy_hits.append(url)
        if "wccftech.com" in url:
            return httpx.Response(200, content=png_bytes, headers={"content-type": "image/png"})
        return httpx.Response(404)

    doc = BriefingDocument(
        edition_date="2026-11-27",
        overview="测试",
        headlines=[
            HeadlineItem(
                cluster_id=1,
                category="AI 与半导体行业",
                title="H1",
                summary="S1",
                cover_image="https://cdn.mos.cms.futurecdn.net/cover1.png",
            ),
            HeadlineItem(
                cluster_id=2,
                category="GPU / 显卡",
                title="H2",
                summary="S2",
                cover_image="https://cdn.wccftech.com/cover2.png",
            ),
            HeadlineItem(
                cluster_id=3,
                category="存储与内存",
                title="H3",
                summary="S3",
                cover_image="https://broken.invalid/404.jpg",
            ),
        ],
    )
    cfg = NewswireConfig.from_mapping(
        {
            "proxy_url": "http://127.0.0.1:7892",
            "proxied_sources": ["wccftech"],
        }
    )

    direct_client = httpx.AsyncClient(transport=httpx.MockTransport(direct_handler))
    proxy_client = httpx.AsyncClient(transport=httpx.MockTransport(proxy_handler))
    try:
        covers = await inline_cover_images(
            doc,
            cfg,
            direct_client=direct_client,
            proxy_client=proxy_client,
        )
    finally:
        await direct_client.aclose()
        await proxy_client.aclose()

    assert set(covers.keys()) == {1, 2}
    assert all(v.startswith("data:image/jpeg;base64,") for v in covers.values())
    assert any("futurecdn.net" in u for u in direct_hits)
    assert any("wccftech.com" in u for u in proxy_hits)


def test_render_briefing_html_builds_cards_and_escapes_html() -> None:
    doc = BriefingDocument(
        edition_date="2026-11-27",
        overview="测试主线 <script>alert(1)</script>",
        triage_model="deepseek/deepseek-v4-flash",
        editor_model="weekly_gemini/gemini-3.8-flash",
        headlines=[
            HeadlineItem(
                cluster_id=1,
                category="GPU / 显卡",
                title="AMD RDNA 5 曝光",
                summary="支持 32 Gbps GDDR7。",
                key_specs=["RDNA 5", "GDDR7"],
                sources=[BriefingSource(name="Tom's Hardware", url="https://example.com/1")],
            )
        ],
        briefs=[
            BriefItem(
                cluster_id=2,
                category="存储与内存",
                title="PCIe 5.0 SSD 发布",
                summary="顺序读取 14500 MB/s。",
                sources=[BriefingSource(name="Guru3D", url="https://example.com/2")],
            )
        ],
    )
    rec = BriefingRecord(
        id=7,
        edition_date="2026-11-27",
        created_ts=1_800_000_000,
        status="ready",
        scanned_count=50,
        passed_count=30,
        item_count=2,
        document=doc,
    )
    ctx = build_render_context(
        rec,
        {1: "data:image/jpeg;base64,AAAA"},
        briefing_title="极客硬件早报",
        font_size="large",
    )
    assert ctx["briefing_title"] == "极客硬件早报"
    assert ctx["fs"]["headline_body"] == "22px"
    assert ctx["footer_models"] == "初筛 deepseek-v4-flash · 主编 gemini-3.8-flash"

    html = render_briefing_html(
        rec,
        {1: "data:image/jpeg;base64,AAAA"},
        briefing_title="极客硬件早报",
        font_size="medium",
        inline_font_css="@font-face { font-family: 'Noto Sans SC'; font-weight: 400; }",
    )
    assert "font-size: 26px;" in html
    assert '"Noto Sans SC"' in html
    assert "@font-face { font-family: 'Noto Sans SC'; font-weight: 400; }" in html
    assert "极客硬件早报" in html
    assert "HARDWARE NEWSWIRE" not in html
    assert "FEATURED HEADLINES" not in html
    assert "QUICK BRIEFS" not in html
    assert "第 #7 期" not in html
    assert "data:image/jpeg;base64,AAAA" in html
    assert "AMD RDNA 5 曝光" in html
    assert "PCIe 5.0 SSD 发布" in html
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


@pytest.mark.asyncio
async def test_inline_noto_font_css_and_image_file_validation(tmp_path: Path) -> None:
    fake_woff2 = b"wOF2\x00\x01\x00\x00fake-subset-font-bytes"
    fake_css = """
    @font-face {
      font-family: 'Noto Sans SC';
      font-style: normal;
      font-weight: 400;
      src: url(https://gstatic.loli.net/l/font?kit=w400) format('woff2');
    }
    @font-face {
      font-family: 'Noto Sans SC';
      font-style: normal;
      font-weight: 700;
      src: url(https://gstatic.loli.net/l/font?kit=w700) format('woff2');
    }
    """

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "fonts.loli.net/css2" in url:
            assert "text=" in url
            return httpx.Response(200, text=fake_css)
        if "gstatic.loli.net/l/font" in url:
            return httpx.Response(200, content=fake_woff2)
        return httpx.Response(404)

    doc = BriefingDocument(
        edition_date="2026-11-27",
        overview="测试字体子集化",
        headlines=[
            HeadlineItem(cluster_id=1, category="GPU / 显卡", title="测试标题", summary="测试内容")
        ],
    )
    rec = BriefingRecord(
        id=1,
        edition_date="2026-11-27",
        created_ts=1_800_000_000,
        status="ready",
        scanned_count=10,
        passed_count=5,
        item_count=1,
        document=doc,
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        css = await inline_noto_font_css(rec, briefing_title="RSS新闻专线", client=client)
    finally:
        await client.aclose()

    assert "font-weight: 400;" in css
    assert "font-weight: 700;" in css
    assert "data:font/woff2;base64," in css

    # Validate real vs poisoned JSON error files saved as .jpg
    bad_jpg = tmp_path / "bad.jpg"
    bad_jpg.write_text('{"code":1,"message":"render deadline exceeded","data":{}}', encoding="utf-8")
    assert is_valid_image_file(bad_jpg) is False

    good_jpg = tmp_path / "good.jpg"
    good_jpg.write_bytes(_make_png_bytes(16, 16, mode="RGB"))
    assert is_valid_image_file(good_jpg) is True


@pytest.mark.asyncio
async def test_inline_noto_font_css_google_variable_dedup_and_proxy_fallback() -> None:
    fake_woff2 = b"wOF2\x00\x01\x00\x00variable-noto-subset"
    broken_woff1 = b"wOFF\x00\x01\x00\x00broken-mirror-stub"
    variable_css = """
    @font-face {
      font-family: 'Noto Sans SC';
      font-style: normal;
      font-weight: 400;
      src: url(https://fonts.gstatic.com/l/font?kit=var123) format('woff2');
    }
    @font-face {
      font-family: 'Noto Sans SC';
      font-style: normal;
      font-weight: 700;
      src: url(https://fonts.gstatic.com/l/font?kit=var123) format('woff2');
    }
    """

    doc = BriefingDocument(
        edition_date="2026-12-01",
        overview="可变字体去重与代理回退测试",
        headlines=[
            HeadlineItem(cluster_id=1, category="GPU / 显卡", title="测试", summary="内容")
        ],
    )
    rec = BriefingRecord(
        id=2,
        edition_date="2026-12-01",
        created_ts=1_800_000_000,
        status="ready",
        scanned_count=10,
        passed_count=5,
        item_count=1,
        document=doc,
    )

    # Case 1: Google Fonts direct succeeds and deduplicates shared variable font URL
    font_downloads: list[str] = []

    def google_ok_handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "fonts.googleapis.com/css2" in url:
            return httpx.Response(200, text=variable_css)
        if "fonts.gstatic.com/l/font" in url:
            font_downloads.append(url)
            return httpx.Response(200, content=fake_woff2)
        return httpx.Response(404)

    direct_ok = httpx.AsyncClient(transport=httpx.MockTransport(google_ok_handler))
    try:
        css = await inline_noto_font_css(rec, briefing_title="硬件电讯社", client=direct_ok)
    finally:
        await direct_ok.aclose()

    assert len(font_downloads) == 1
    assert css.count("@font-face") == 1
    assert "font-weight: 400 700;" in css
    assert "data:font/woff2;base64," in css

    # Case 2: Direct Google blocked & loli mirror returns broken wOFF -> proxy Google succeeds
    def direct_broken_handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "fonts.googleapis.com" in url:
            raise httpx.ConnectTimeout("blocked")
        if "fonts.loli.net/css2" in url:
            return httpx.Response(200, text=variable_css.replace("fonts.gstatic.com", "gstatic.loli.net"))
        if "gstatic.loli.net" in url:
            return httpx.Response(200, content=broken_woff1)
        return httpx.Response(404)

    proxy_hits: list[str] = []

    def proxy_ok_handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        proxy_hits.append(url)
        if "fonts.googleapis.com/css2" in url:
            return httpx.Response(200, text=variable_css)
        if "fonts.gstatic.com/l/font" in url:
            return httpx.Response(200, content=fake_woff2)
        return httpx.Response(404)

    direct_bad = httpx.AsyncClient(transport=httpx.MockTransport(direct_broken_handler))
    proxy_ok = httpx.AsyncClient(transport=httpx.MockTransport(proxy_ok_handler))
    try:
        css_proxy = await inline_noto_font_css(
            rec,
            briefing_title="硬件电讯社",
            client=direct_bad,
            proxy_client=proxy_ok,
        )
        # Without proxy, broken loli wOFF stub is rejected and returns ""
        css_no_proxy = await inline_noto_font_css(
            rec,
            briefing_title="硬件电讯社",
            client=direct_bad,
        )
    finally:
        await direct_bad.aclose()
        await proxy_ok.aclose()

    assert "font-weight: 400 700;" in css_proxy
    assert any("fonts.googleapis.com/css2" in u for u in proxy_hits)
    assert css_no_proxy == ""
