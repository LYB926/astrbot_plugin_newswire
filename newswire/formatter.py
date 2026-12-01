"""Plain-text formatters for Stage 2 briefings, status dashboards, and command feedback."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from .config import NewswireConfig
from .models import (
    BriefingRecord,
    DeliverySummary,
    SourcePollResult,
    SourceState,
)


def _fmt_ts(ts: int | None, tz: ZoneInfo) -> str:
    if not ts:
        return "从未"
    return datetime.fromtimestamp(ts, tz=tz).strftime("%m-%d %H:%M")


def format_briefing_text(
    record: BriefingRecord,
    *,
    briefing_title: str = "RSS新闻专线",
) -> str:
    """Format a structured BriefingRecord as clean, scannable Chinese plain text."""
    doc = record.document
    title = briefing_title.strip() or "RSS新闻专线"
    lines: list[str] = [
        f"📰 {title} · {doc.edition_date}",
        f"今日主线：{doc.overview}",
    ]

    if doc.headlines:
        lines.append("")
        lines.append("━━ 重点头条 ━━")
        for idx, item in enumerate(doc.headlines, 1):
            lines.append(f"{idx}. [{item.category}] {item.title}")
            lines.append(f"   {item.summary}")
            if item.key_specs:
                lines.append(f"   核心参数：{' · '.join(item.key_specs)}")
            if item.sources:
                src_text = " / ".join(f"{s.name} {s.url}" for s in item.sources[:2])
                lines.append(f"   来源：{src_text}")

    if doc.briefs:
        lines.append("")
        lines.append("━━ 精炼快讯 ━━")
        for idx, item in enumerate(doc.briefs, 1):
            src_part = ""
            if item.sources:
                first = item.sources[0]
                src_part = f"（{first.name} {first.url}）"
            lines.append(f"{idx}. [{item.category}] {item.title}")
            lines.append(f"   {item.summary}{src_part}")

    lines.append("")
    lines.append(
        f"— 扫描 {record.scanned_count} 条 · 规则过检 {record.passed_count} 条 · "
        f"本期 {len(doc.headlines)} 头条 + {len(doc.briefs)} 快讯 —"
    )
    return "\n".join(lines)


def format_poll_report(results: list[SourcePollResult]) -> str:
    if not results:
        return "未启用任何 RSS 信源。"

    lines = ["📡 RSS 增量拉取完成："]
    total_inserted = 0
    total_passed = 0
    total_filtered = 0
    for r in results:
        proxy_tag = " [代理]" if r.used_proxy else ""
        if not r.ok:
            lines.append(f"- {r.source_name}{proxy_tag}: ❌ {r.error} ({r.elapsed_ms:.0f}ms)")
        elif r.not_modified:
            lines.append(f"- {r.source_name}{proxy_tag}: ⏭ 304 无更新 ({r.elapsed_ms:.0f}ms)")
        else:
            total_inserted += r.inserted_count
            total_passed += r.passed_count
            total_filtered += r.filtered_count
            lines.append(
                f"- {r.source_name}{proxy_tag}: ✅ 抓到 {r.fetched_count} 条，"
                f"新增 {r.inserted_count}（过检 {r.passed_count} / 过滤 {r.filtered_count}）"
                f" ({r.elapsed_ms:.0f}ms)"
            )
    lines.append(
        f"合计新增入库 {total_inserted} 条（规则过检 {total_passed} / 过滤 {total_filtered}）。"
    )
    return "\n".join(lines)


def format_status_report(
    config: NewswireConfig,
    states: dict[str, SourceState],
    *,
    recent_counts: tuple[int, int, int],
    latest_briefing: BriefingRecord | None,
    next_poll_dt: datetime | None,
    next_push_dt: datetime | None,
) -> str:
    tz = config.tzinfo
    total_recent, passed_recent, filtered_recent = recent_counts

    triage_desc = " → ".join(config.triage_provider_ids) or "默认回退"
    editor_desc = " → ".join(config.editor_provider_ids) or "默认回退"
    lines = [f"📊 {config.briefing_title} 运行状态"]
    lines.append(f"模型配置：初筛={triage_desc} | 主编={editor_desc}")
    font_label = {"small": "小", "medium": "中", "large": "大"}.get(config.font_size, "大")
    render_desc = f"杂志长图(字号:{font_label})" if config.render_mode == "image" else "纯文本"
    lines.append(
        f"版面设定：{config.headline_count} 头条 + {config.brief_count} 快讯"
        f"（初筛候选池目标 {config.candidate_target_count} / 上限 {config.candidate_pool_limit}）"
        f" | 输出={render_desc}"
    )
    lines.append(
        f"定时调度：轮询每 {config.poll_interval_hours}h"
        f"（下次 {next_poll_dt.astimezone(tz).strftime('%m-%d %H:%M') if next_poll_dt else '未启'}）"
        f" | 每日推送 {config.daily_push_time or '已关闭'}"
        f"（下次 {next_push_dt.astimezone(tz).strftime('%m-%d %H:%M') if next_push_dt else '未启'}）"
    )
    lines.append(f"推送订阅：共 {len(config.target_sessions)} 个目标会话")
    lines.append(
        f"近 {config.lookback_hours}h 文章池：共 {total_recent} 条"
        f"（规则过检 {passed_recent} / 规则过滤 {filtered_recent}）"
    )
    if latest_briefing:
        lines.append(
            f"最新简报：{latest_briefing.edition_date}（#{latest_briefing.id}，"
            f"{latest_briefing.item_count} 条，生成于 {_fmt_ts(latest_briefing.created_ts, tz)}）"
        )
    else:
        lines.append("最新简报：暂无已归档简报")

    lines.append("")
    lines.append("信源健康度：")
    specs = config.active_source_specs()
    if not specs:
        lines.append("- 尚未配置任何 RSS 信源，请在插件 WebUI 的「RSS 订阅源列表」中添加。")
    for spec in specs:
        key = spec.key
        name = spec.name
        proxy_tag = " [代理]" if config.should_use_proxy(key) else ""
        st = states.get(key)
        if not st:
            lines.append(f"- {name}{proxy_tag}: 尚未拉取")
        elif st.consecutive_failures > 0:
            lines.append(
                f"- {name}{proxy_tag}: ⚠️ 连续失败 {st.consecutive_failures} 次 "
                f"({st.last_error or '未知错误'}) | 上次成功 {_fmt_ts(st.last_success_at, tz)}"
            )
        else:
            lines.append(
                f"- {name}{proxy_tag}: ✅ HTTP {st.last_http_status or 200} | "
                f"上次 {_fmt_ts(st.last_poll_at, tz)} | 条目 {st.last_entry_count}"
            )
    return "\n".join(lines)


def format_delivery_summary(summary: DeliverySummary, *, mode_label: str = "推送") -> str:
    lines = [
        f"📮 简报 #{summary.briefing_id} {mode_label}完成："
        f"目标 {summary.total_targets} | 成功 {summary.sent} | "
        f"跳过(已推送) {summary.skipped} | 失败 {summary.failed}"
    ]
    for umo, err in summary.errors.items():
        lines.append(f"- 失败 {umo}: {err}")
    return "\n".join(lines)


def format_help_text(*, briefing_title: str = "RSS新闻专线") -> str:
    """Format a concise Chinese command cheat sheet for /nw help (admin-only)."""
    title = briefing_title.strip() or "RSS新闻专线"
    lines = [
        f"📖 {title} · /nw 指令速查",
        "",
        "【所有人可用】",
        "- /nw today — 查看今日最新简报（未生成时回退最近一期；0 模型消耗，改样式后自动重绘）",
        "- /nw status — 查看信源健康度、文章池统计、模型配置与下次调度时间",
        "",
        "【仅管理员可用】",
        "- /nw help — 显示本命令速查菜单",
        "- /nw fetch — 手动执行一次全源 RSS 增量拉取（不调模型、不推送）",
        "- /nw run [force] — 拉取并生成今日简报，仅当前会话预览（不群发；加 force 强制重跑模型并重绘）",
        "- /nw push [force] — 推送今日已生成简报至全部已订阅会话（0 模型消耗；加 force 强制重绘并无视防重）",
        "- /nw test_push [force] — 一键执行「拉取 → 生成 → 渲染 → 群发」（加 force 强制重跑重推）",
        "- /nw sub — 将当前会话加入定时推送列表（同步至 WebUI 配置）",
        "- /nw unsub — 将当前会话移出定时推送列表（同步至 WebUI 配置）",
        "",
        "💡 提示：force 参数兼容 force / --force / -f / 1 / true / 强制；"
        "仅当天首次生成或显式加 force 时才会请求大模型。",
    ]
    return "\n".join(lines)
