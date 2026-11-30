"""Prompt builders and strict JSON extraction helpers for Pass A (初筛) and Pass B (主编)."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime

from .models import HARDWARE_CATEGORIES, BriefingRecord, FusedCluster, StoredArticle
from .sources import SourceSpec, get_source_name

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.IGNORECASE | re.DOTALL)


def extract_json_object(raw_text: str) -> str:
    """Extract a clean JSON object string from LLM output (handles <think> and code fences)."""
    cleaned = _THINK_BLOCK_RE.sub("", raw_text or "").strip()
    fence_match = _CODE_FENCE_RE.search(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    if cleaned.startswith("{") and cleaned.endswith("}"):
        return cleaned

    start = cleaned.find("{")
    if start == -1:
        return cleaned

    depth = 0
    in_string = False
    escape = False
    for idx in range(start, len(cleaned)):
        ch = cleaned[idx]
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return cleaned[start : idx + 1]

    return cleaned[start:]


def _format_recent_briefing_lines(
    recent_briefings: list[BriefingRecord] | None,
    *,
    max_items: int = 45,
) -> str:
    """Format prior published headlines/briefs as compact lines for cross-day semantic dedup."""
    if not recent_briefings:
        return ""
    lines: list[str] = []
    for rec in recent_briefings:
        doc = rec.document
        date_str = rec.edition_date
        for item in (*doc.headlines, *doc.briefs):
            if len(lines) >= max_items:
                break
            title = item.title.strip()
            if not title:
                continue
            summary = item.summary.strip().replace("\n", " ")
            if len(summary) > 80:
                summary = summary[:79].rstrip() + "…"
            line = f"- {date_str} | {title} — {summary}" if summary else f"- {date_str} | {title}"
            lines.append(line)
        if len(lines) >= max_items:
            break
    return "\n".join(lines)


def build_triage_prompts(
    articles: list[StoredArticle],
    *,
    target_candidates: int,
    source_map: Mapping[str, SourceSpec] | None = None,
    briefing_title: str = "RSS新闻专线",
    recent_briefings: list[BriefingRecord] | None = None,
) -> tuple[str, str]:
    """Build (system_prompt, user_prompt) for Pass A (初筛模型)."""
    title = briefing_title.strip() or "RSS新闻专线"
    categories_str = "、".join(HARDWARE_CATEGORIES)
    recent_block = _format_recent_briefing_lines(recent_briefings)
    cross_day_rule = (
        "6. 跨日语义去重：用户消息中提供了近 72 小时已播报的往期简报条目。"
        "如果某条候选新闻只是其他媒体晚了一两天滞后跟进同一事件、同一份研报或同一爆料，且没有实质性新进展，"
        "必须直接淘汰并将其 id 放入 dropped_article_ids；仅当出现明确的新后续（如官方正式回应、实测数据、价格反转、补丁上线）时才允许保留，"
        "并在 topic/reason 中明确标注“后续/新进展”。\n"
        if recent_block
        else ""
    )
    system_prompt = (
        f"你是『{title}』的初筛编辑（Pass A）。"
        "你的职责是从多源 RSS 资讯条目中剔除噪音、将报道同一事件的条目合并为事件簇，"
        "并按关注度与信息价值保留足够多的候选事件簇，交给后续的主编模型做最终选题和中文撰稿。\n\n"
        "严格遵守以下规则：\n"
        "1. 剔除噪音内容：电商促销/导购/折扣贴、明显广告软文、低信息量水帖或与当前订阅源主领域明显无关的杂讯，"
        "把这些条目的 id 放入 dropped_article_ids。\n"
        "2. 跨源事件聚类：如果多个信源报道的是同一个真实事件（如同一产品发布、同一技术更新、同一行业动态），"
        "必须合并进同一个 cluster 的 article_ids；每篇文章 id 最多只能出现在一个 cluster 中，且不能同时出现在 dropped_article_ids。\n"
        f"3. 板块分类（category）：给出简洁的中文分类标签（2~8 字）；若内容属于 PC 硬件与半导体领域，优先从以下标签选择：{categories_str}。\n"
        f"4. 宽进严出：按关注度 score（1~10 整数）从高到低排序，最多保留前 {target_candidates} 个候选事件簇"
        "（不要为了凑数保留明显噪音，但也不要过早删掉有价值的资讯）。\n"
        "5. 只输出合法 JSON，不要输出任何解释或额外文字。\n"
        f"{cross_day_rule}"
        "JSON 结构如下：\n"
        '{\n'
        '  "clusters": [\n'
        '    {\n'
        '      "cluster_id": 1,\n'
        '      "topic": "简明事件主题（中英文均可，<=40字）",\n'
        '      "category": "核心分类",\n'
        '      "score": 9,\n'
        '      "article_ids": [101, 108],\n'
        '      "reason": "一句话说明核心看点"\n'
        '    }\n'
        '  ],\n'
        '  "dropped_article_ids": [103, 109]\n'
        '}'
    )

    cards = []
    for art in articles:
        lead_source = art.summary_text or art.content_text
        lead = lead_source[:240].strip()
        ts_iso = datetime.fromtimestamp(art.published_ts, tz=UTC).strftime(
            "%Y-%m-%dT%H:%MZ"
        )
        cards.append(
            {
                "id": art.id,
                "src": get_source_name(art.source_key, source_map),
                "ts": ts_iso,
                "title": art.title,
                "tags": art.tags[:6],
                "lead": lead,
            }
        )

    history_prefix = (
        f"近 72 小时已播报往期简报条目（跨日去重参考，同事件滞后跟进无新进展请直接丢弃）：\n{recent_block}\n\n"
        if recent_block
        else ""
    )
    user_prompt = (
        f"{history_prefix}"
        f"以下是待初筛的 {len(cards)} 条候选新闻卡片，请按要求去噪、聚类并保留最多 {target_candidates} 个候选事件簇：\n"
        + json.dumps(cards, ensure_ascii=False)
    )
    return system_prompt, user_prompt


def build_editor_prompts(
    fused_clusters: list[FusedCluster],
    *,
    edition_date: str,
    headline_count: int,
    brief_count: int,
    briefing_title: str = "RSS新闻专线",
    recent_briefings: list[BriefingRecord] | None = None,
) -> tuple[str, str]:
    """Build (system_prompt, user_prompt) for Pass B (主编模型)."""
    title = briefing_title.strip() or "RSS新闻专线"
    categories_str = "、".join(HARDWARE_CATEGORIES)
    recent_block = _format_recent_briefing_lines(recent_briefings)
    cross_day_editor_note = (
        "同时务必对照「近 72 小时已播报往期简报」做二次把关：若某个候选簇只是其他媒体滞后报道往期已发过的同一事件且无实质新进展，"
        "坚决淘汰不要再选；若确属重大后续新进展，必须在标题和导读中突出“最新进展”，避免复读往期内容。\n"
        if recent_block
        else ""
    )
    system_prompt = (
        f"你是『{title}』的总编兼主笔（Pass B），负责将多源 RSS 候选资讯精选并撰写为专业、易读的每日中文简报。\n\n"
        "你会收到一批经过初筛模型去重聚类的候选事件簇（数量多于最终发稿量）。你的任务分为两步：\n"
        f"【第一步 · 终审选题】亲自从候选事件簇中拍板选出最多 {headline_count} 条最重磅的『重点头条』(headlines)"
        f" 和最多 {brief_count} 条值得关注的『精炼快讯』(briefs)，淘汰其余次要候选。"
        "若合格候选数量不足，按实际条数如实输出，严禁编造或重复同一事件。兼顾各板块的丰富度。\n"
        f"{cross_day_editor_note}"
        "【第二步 · 专业中文撰稿】\n"
        "1. 语言风格：克制、干练、懂行，拒绝标题党与营销腔，不编造原文中不存在的数据或结论。\n"
        "2. 关键事实必须保留：型号、版本号、核心参数、规模数字、金额/价格、发布时间等硬核信息不可丢失。\n"
        "3. 字数规范：\n"
        "   - overview：一句话概括今日主线（<= 50 字）。\n"
        "   - headlines：title <= 28 字；summary 为 80~120 字深度导读；key_specs 为 2~4 个短关键词/核心参数徽章。\n"
        "   - briefs：title <= 24 字；summary 为 40~70 字精炼快讯。\n"
        f"4. category 给出简洁的中文分类标签（2~8 字）；若属 PC 硬件与半导体领域，优先使用：{categories_str}。\n"
        "5. 每条头条与快讯必须填写候选池中对应的 cluster_id（整数），且不可重复使用同一个 cluster_id。\n"
        "6. 只输出严格合法的 JSON，不要附加任何说明。JSON 结构如下：\n"
        '{\n'
        f'  "edition_date": "{edition_date}",\n'
        '  "overview": "一句话概括今日主线",\n'
        '  "headlines": [\n'
        '    {\n'
        '      "cluster_id": 1,\n'
        '      "category": "核心分类",\n'
        '      "title": "中文标题",\n'
        '      "summary": "80~120字深度导读",\n'
        '      "key_specs": ["标签1", "标签2"]\n'
        '    }\n'
        '  ],\n'
        '  "briefs": [\n'
        '    {\n'
        '      "cluster_id": 4,\n'
        '      "category": "核心分类",\n'
        '      "title": "中文短标题",\n'
        '      "summary": "40~70字精炼快讯"\n'
        '    }\n'
        '  ]\n'
        '}'
    )

    payload = []
    for cluster in fused_clusters:
        payload.append(
            {
                "cluster_id": cluster.cluster_id,
                "topic": cluster.topic,
                "category_hint": cluster.category,
                "triage_score": cluster.score,
                "primary_source": cluster.primary_source,
                "sources": [s.name for s in cluster.sources],
                "material": cluster.fused_text,
            }
        )

    history_block = (
        f"近 72 小时已播报往期简报条目（跨日防重复参考）：\n{recent_block}\n\n"
        if recent_block
        else ""
    )
    user_prompt = (
        f"简报日期：{edition_date}。\n"
        f"{history_block}"
        f"以下是初筛提供的 {len(payload)} 个候选事件簇，请你作为主编最终选出最多 {headline_count} 条重点头条"
        f"与最多 {brief_count} 条精炼快讯并输出中文简报 JSON：\n"
        + json.dumps(payload, ensure_ascii=False)
    )
    return system_prompt, user_prompt
