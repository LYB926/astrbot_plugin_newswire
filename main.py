"""AstrBot plugin entrypoint for astrbot_plugin_newswire (RSS新闻专线)."""

from __future__ import annotations

import asyncio
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star, StarTools

try:
    from .newswire.config import NewswireConfig
    from .newswire.formatter import (
        format_briefing_text,
        format_delivery_summary,
        format_help_text,
        format_poll_report,
        format_status_report,
    )
    from .newswire.models import BriefingRecord
    from .newswire.pipeline import NewswirePipeline
    from .newswire.renderer import (
        BRIEFING_HTML_TEMPLATE,
        HTML_RENDER_OPTIONS,
        build_render_context,
        inline_cover_images,
        inline_noto_font_css,
        is_valid_image_file,
        render_cache_signature,
    )
    from .newswire.scheduler import NewswireScheduler
    from .newswire.storage import NewswireStorage
except ImportError:  # pragma: no cover - direct import outside package loader
    from newswire.config import NewswireConfig
    from newswire.formatter import (
        format_briefing_text,
        format_delivery_summary,
        format_help_text,
        format_poll_report,
        format_status_report,
    )
    from newswire.models import BriefingRecord
    from newswire.pipeline import NewswirePipeline
    from newswire.renderer import (
        BRIEFING_HTML_TEMPLATE,
        HTML_RENDER_OPTIONS,
        build_render_context,
        inline_cover_images,
        inline_noto_font_css,
        is_valid_image_file,
        render_cache_signature,
    )
    from newswire.scheduler import NewswireScheduler
    from newswire.storage import NewswireStorage


class _AstrBotLLMCaller:
    """Adapter bridging NewswirePipeline.LLMCaller to AstrBot Context.llm_generate."""

    def __init__(self, context: Context) -> None:
        self._context = context

    async def generate(
        self,
        *,
        provider_id: str | None,
        system_prompt: str,
        prompt: str,
    ) -> str:
        if not provider_id:
            raise RuntimeError(
                "未找到可用的语言模型提供商，请在插件配置中设置「初筛模型列表」和「主编模型列表」。"
            )
        response = await self._context.llm_generate(
            chat_provider_id=provider_id,
            prompt=prompt,
            system_prompt=system_prompt,
        )
        text = getattr(response, "completion_text", None)
        if not text:
            raise RuntimeError(f"模型 {provider_id} 返回了空内容。")
        return str(text)


def _is_force_flag(arg: str) -> bool:
    return arg.strip().lower() in {"force", "--force", "-f", "1", "true", "强制"}


class NewswirePlugin(Star):
    """RSS新闻专线：多源 RSS 增量抓取、双模型筛选撰稿与杂志长图定时推送插件。"""

    def __init__(self, context: Context, config: AstrBotConfig | None = None) -> None:
        super().__init__(context)
        self._raw_config: Any = config if config is not None else {}
        self._migrate_legacy_provider_keys()
        self._settings = NewswireConfig.from_mapping(self._raw_config)
        self._data_dir = Path(StarTools.get_data_dir("astrbot_plugin_newswire"))
        self._renders_dir = self._data_dir / "renders"
        self._storage = NewswireStorage(self._data_dir / "newswire.db")
        self._pipeline = NewswirePipeline(self._storage)
        self._llm = _AstrBotLLMCaller(context)
        self._scheduler: NewswireScheduler | None = None
        self._run_lock = asyncio.Lock()
        self._initialized = False

    def _migrate_legacy_provider_keys(self) -> None:
        """Migrate legacy single-provider keys into ordered provider lists once."""
        if not (
            hasattr(self._raw_config, "__contains__")
            and hasattr(self._raw_config, "__setitem__")
            and hasattr(self._raw_config, "pop")
        ):
            return
        changed = False
        for legacy_key, list_key in (
            ("triage_provider_id", "triage_provider_ids"),
            ("editor_provider_id", "editor_provider_ids"),
        ):
            if legacy_key not in self._raw_config:
                continue
            legacy_val = str(self._raw_config.get(legacy_key) or "").strip()
            existing = self._raw_config.get(list_key)
            has_entries = bool(
                existing.strip()
                if isinstance(existing, str)
                else (
                    isinstance(existing, (list, tuple, set))
                    and any(str(item).strip() for item in existing)
                )
            )
            if not has_entries and legacy_val:
                self._raw_config[list_key] = [legacy_val]
            self._raw_config.pop(legacy_key, None)
            changed = True
        if changed:
            save_fn = getattr(self._raw_config, "save_config", None)
            if callable(save_fn):
                save_fn()

    def _current_config(self) -> NewswireConfig:
        self._settings = NewswireConfig.from_mapping(self._raw_config)
        return self._settings

    async def initialize(self) -> None:
        """Initialize SQLite storage and start APScheduler background jobs."""
        if self._initialized:
            return
        await self._storage.initialize()
        cfg = self._current_config()
        self._scheduler = NewswireScheduler(cfg)
        self._scheduler.configure(
            on_poll=self._scheduled_poll_job,
            on_daily_push=self._scheduled_daily_push_job,
        )
        self._scheduler.start()
        self._initialized = True
        logger.info("[newswire] 插件已初始化，数据目录: %s", self._data_dir)

    async def terminate(self) -> None:
        """Stop scheduler and close SQLite connection cleanly."""
        if self._scheduler is not None:
            self._scheduler.shutdown()
            self._scheduler = None
        await self._storage.close()
        self._initialized = False
        logger.info("[newswire] 插件已停止并释放资源。")

    async def _ensure_initialized(self) -> None:
        if not self._initialized:
            await self.initialize()

    async def _resolve_fallback_provider_id(self, umo: str | None = None) -> str | None:
        """Find a fallback chat provider ID when plugin config leaves models unset."""
        target_umo = umo
        if not target_umo:
            sessions = self._current_config().target_sessions
            if sessions:
                target_umo = sessions[0]

        if target_umo and hasattr(self.context, "get_current_chat_provider_id"):
            try:
                pid = await self.context.get_current_chat_provider_id(umo=target_umo)
                if pid:
                    return str(pid)
            except Exception as exc:
                logger.debug("[newswire] 获取会话默认模型失败: %s", exc)

        if hasattr(self.context, "get_all_providers"):
            try:
                providers = self.context.get_all_providers() or []
                for prov in providers:
                    meta_fn = getattr(prov, "meta", None)
                    if callable(meta_fn):
                        meta = meta_fn()
                        pid = getattr(meta, "id", None)
                        if pid:
                            return str(pid)
                    pid = getattr(prov, "id", None)
                    if pid:
                        return str(pid)
            except Exception as exc:
                logger.debug("[newswire] 枚举全部模型提供商失败: %s", exc)
        return None

    async def _render_briefing_image(
        self,
        record: BriefingRecord,
        cfg: NewswireConfig,
        *,
        force: bool = False,
    ) -> str | None:
        """Render a briefing via AstrBot's html_render with local file caching and safe fallback."""
        if cfg.render_mode != "image":
            return None

        sig = render_cache_signature(cfg.briefing_title, cfg.font_size)
        expected_stem = f"briefing_{record.id}_{sig}"

        if not force and record.rendered_path:
            if record.rendered_path.startswith(("http://", "https://")):
                return record.rendered_path
            existing = Path(record.rendered_path)
            if existing.is_file() and existing.stem == expected_stem:
                if is_valid_image_file(existing):
                    return record.rendered_path
                logger.warning(
                    "[newswire] 检测到损坏的缓存图片 (%s)，已清理并重新渲染。",
                    existing,
                )
                existing.unlink(missing_ok=True)

        try:
            covers, font_css = await asyncio.gather(
                inline_cover_images(record.document, cfg),
                inline_noto_font_css(
                    record,
                    briefing_title=cfg.briefing_title,
                    proxy_url=cfg.proxy_url,
                ),
            )
            if font_css:
                logger.info(
                    "[newswire] 已内联 Noto Sans SC 子集字体 (%.1f KB)",
                    len(font_css) / 1024,
                )
            else:
                logger.warning("[newswire] Noto Sans SC 子集字体内联失败，本次长图将回退系统字体。")
            tmpl_data = build_render_context(
                record,
                covers,
                briefing_title=cfg.briefing_title,
                font_size=cfg.font_size,
                inline_font_css=font_css,
            )
            rendered = await self.html_render(
                BRIEFING_HTML_TEMPLATE,
                tmpl_data,
                return_url=False,
                options=HTML_RENDER_OPTIONS,
            )
            if not rendered:
                logger.warning("[newswire] html_render 返回空路径，自动降级为纯文本。")
                return None

            final_path = str(rendered)
            if not final_path.startswith(("http://", "https://")):
                src = Path(final_path)
                if not src.is_file():
                    logger.warning("[newswire] 渲染文件不存在 (%s)，自动降级为纯文本。", final_path)
                    return None
                if not is_valid_image_file(src):
                    snippet = src.read_text(encoding="utf-8", errors="replace")[:200].strip()
                    logger.warning(
                        "[newswire] html_render 返回了无效图片文件 (%s): %s，自动降级为纯文本。",
                        final_path,
                        snippet or "<binary>",
                    )
                    return None
                self._renders_dir.mkdir(parents=True, exist_ok=True)
                ext = src.suffix or ".jpg"
                cached = self._renders_dir / f"{expected_stem}{ext}"
                if src.resolve() != cached.resolve():
                    shutil.copyfile(src, cached)
                final_path = str(cached)

            await self._storage.update_rendered_path(record.id, final_path)
            record.rendered_path = final_path
            return final_path
        except Exception as exc:
            logger.warning("[newswire] html_render 渲染失败，自动降级为纯文本: %s", exc)
            return None

    async def _send_briefing_to_umo(
        self,
        umo: str,
        image_path: str | None,
        fallback_text: str,
    ) -> bool:
        if image_path:
            if image_path.startswith(("http://", "https://")):
                chain = MessageChain().url_image(image_path)
            else:
                chain = MessageChain().file_image(image_path)
        else:
            chain = MessageChain().message(fallback_text)
        return bool(await self.context.send_message(umo, chain))

    def _save_target_sessions(self, sessions: list[str]) -> None:
        self._raw_config["target_sessions"] = sessions
        save_fn = getattr(self._raw_config, "save_config", None)
        if callable(save_fn):
            save_fn()
        self._current_config()

    # ---- Scheduled background jobs ----

    async def _scheduled_poll_job(self) -> None:
        try:
            await self._ensure_initialized()
            cfg = self._current_config()
            results = await self._pipeline.poll_all(cfg)
            ok_cnt = sum(1 for r in results if r.ok)
            inserted_cnt = sum(r.inserted_count for r in results)
            logger.info(
                "[newswire] 定时轮询完成: %d/%d 源成功, 新增入库 %d 条",
                ok_cnt,
                len(results),
                inserted_cnt,
            )
        except Exception as exc:
            logger.exception("[newswire] 定时轮询任务异常: %s", exc)

    async def _scheduled_daily_push_job(self) -> None:
        if self._run_lock.locked():
            logger.warning("[newswire] 每日推送触发时已有任务在运行，跳过本次并发执行。")
            return
        async with self._run_lock:
            try:
                await self._ensure_initialized()
                cfg = self._current_config()
                if not cfg.target_sessions:
                    logger.info("[newswire] 每日推送触发，但 target_sessions 为空，跳过推送。")
                    return
                fallback_pid = await self._resolve_fallback_provider_id()
                record, _, notice = await self._pipeline.build_briefing(
                    cfg,
                    self._llm,
                    force=False,
                    fallback_provider_id=fallback_pid,
                    poll_first=True,
                )
                if record is None:
                    logger.warning("[newswire] 每日简报未生成: %s", notice)
                    return
                logger.info(
                    "[newswire] 简报 #%d (%s) 已就绪: 初筛=%s | 主编=%s",
                    record.id,
                    record.edition_date,
                    record.document.triage_model,
                    record.document.editor_model,
                )
                rendered_text = format_briefing_text(record, briefing_title=cfg.briefing_title)
                image_path = await self._render_briefing_image(record, cfg, force=False)

                async def _sender(umo: str, text_payload: str) -> bool:
                    return await self._send_briefing_to_umo(umo, image_path, text_payload)

                summary = await self._pipeline.deliver_briefing(
                    record,
                    cfg.target_sessions,
                    _sender,
                    rendered_text,
                    force=False,
                )
                logger.info(
                    "[newswire] 每日简报 #%d 推送结束(%s): sent=%d skipped=%d failed=%d",
                    record.id,
                    "image" if image_path else "text",
                    summary.sent,
                    summary.skipped,
                    summary.failed,
                )
            except Exception as exc:
                logger.exception("[newswire] 每日推送任务异常: %s", exc)

    # ---- Chat command group: /nw ----

    @filter.command_group("nw")
    def nw(self):
        """RSS新闻专线指令组：/nw today|status|help|fetch|run|test_push|push|sub|unsub"""

    @filter.permission_type(filter.PermissionType.ADMIN)
    @nw.command("help")
    async def cmd_help(self, event: AstrMessageEvent):
        """查看完整命令速查菜单（仅管理员）"""
        cfg = self._current_config()
        yield event.plain_result(format_help_text(briefing_title=cfg.briefing_title))

    @nw.command("today")
    async def cmd_today(self, event: AstrMessageEvent):
        """查看今日最新简报"""
        await self._ensure_initialized()
        cfg = self._current_config()
        today_str = datetime.fromtimestamp(time.time(), tz=cfg.tzinfo).strftime("%Y-%m-%d")
        record = await self._storage.get_latest_briefing(today_str)
        is_fallback_edition = False
        if record is None:
            record = await self._storage.get_latest_briefing()
            if record is None:
                yield event.plain_result("今日简报尚未生成，管理员可发送 /nw run 立即生成预览。")
                return
            is_fallback_edition = True

        image_path = await self._render_briefing_image(record, cfg, force=False)
        if image_path:
            if is_fallback_edition:
                yield event.plain_result(
                    f"今日（{today_str}）简报尚未生成，以下为最近一期（{record.edition_date}）："
                )
            yield event.image_result(image_path)
            return

        text = format_briefing_text(record, briefing_title=cfg.briefing_title)
        if is_fallback_edition:
            text = f"今日（{today_str}）简报尚未生成，以下为最近一期（{record.edition_date}）：\n\n{text}"
        yield event.plain_result(text)

    @nw.command("status")
    async def cmd_status(self, event: AstrMessageEvent):
        """查看信源健康度、文章池与调度状态"""
        await self._ensure_initialized()
        cfg = self._current_config()
        since_ts = int(time.time()) - cfg.lookback_hours * 3600
        states = await self._storage.list_source_states()
        recent_counts = await self._storage.count_recent_articles(since_ts)
        latest = await self._storage.get_latest_briefing()
        next_poll = self._scheduler.next_poll_time() if self._scheduler else None
        next_push = self._scheduler.next_push_time() if self._scheduler else None
        yield event.plain_result(
            format_status_report(
                cfg,
                states,
                recent_counts=recent_counts,
                latest_briefing=latest,
                next_poll_dt=next_poll,
                next_push_dt=next_push,
            )
        )

    @filter.permission_type(filter.PermissionType.ADMIN)
    @nw.command("fetch")
    async def cmd_fetch(self, event: AstrMessageEvent):
        """手动执行一次全源 RSS 增量拉取"""
        await self._ensure_initialized()
        cfg = self._current_config()
        results = await self._pipeline.poll_all(cfg)
        yield event.plain_result(format_poll_report(results))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @nw.command("run")
    async def cmd_run(self, event: AstrMessageEvent, mode: str = ""):
        """拉取并生成今日简报（仅当前会话预览，不群发；加 force 忽略当日缓存重跑）"""
        if self._run_lock.locked():
            yield event.plain_result("⏳ 简报生成任务正在运行中，请稍候再试。")
            return
        force = _is_force_flag(mode)
        async with self._run_lock:
            try:
                await self._ensure_initialized()
                cfg = self._current_config()
                fallback_pid = await self._resolve_fallback_provider_id(event.unified_msg_origin)
                record, _, notice = await self._pipeline.build_briefing(
                    cfg,
                    self._llm,
                    force=force,
                    fallback_provider_id=fallback_pid,
                    poll_first=True,
                )
                if record is None:
                    yield event.plain_result(f"⚠️ 未生成简报：{notice}")
                    return
                logger.info(
                    "[newswire] /nw run 简报 #%d (%s) 已就绪: 初筛=%s | 主编=%s",
                    record.id,
                    record.edition_date,
                    record.document.triage_model,
                    record.document.editor_model,
                )
                image_path = await self._render_briefing_image(record, cfg, force=force)
                if image_path:
                    yield event.image_result(image_path)
                    return
                yield event.plain_result(format_briefing_text(record, briefing_title=cfg.briefing_title))
            except Exception as exc:
                logger.exception("[newswire] /nw run 执行失败: %s", exc)
                yield event.plain_result(f"❌ 简报生成失败：{exc}")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @nw.command("test_push")
    async def cmd_test_push(self, event: AstrMessageEvent, mode: str = ""):
        """跑完整管线并推送至全部已订阅目标 SID（可在 WebChat 直接触发测试；加 force 强制重跑重推）"""
        if self._run_lock.locked():
            yield event.plain_result("⏳ 简报生成任务正在运行中，请稍候再试。")
            return
        force = _is_force_flag(mode)
        async with self._run_lock:
            try:
                await self._ensure_initialized()
                cfg = self._current_config()
                if not cfg.target_sessions:
                    yield event.plain_result(
                        "⚠️ 当前未配置任何推送目标会话（target_sessions 为空）。"
                        "请先在目标群发送 /nw sub，或在插件 WebUI 配置中添加 SID。"
                    )
                    return
                fallback_pid = await self._resolve_fallback_provider_id(event.unified_msg_origin)
                record, poll_results, notice = await self._pipeline.build_briefing(
                    cfg,
                    self._llm,
                    force=force,
                    fallback_provider_id=fallback_pid,
                    poll_first=True,
                )
                if record is None:
                    yield event.plain_result(f"⚠️ 测试推送中止：{notice}")
                    return
                logger.info(
                    "[newswire] /nw test_push 简报 #%d (%s) 已就绪: 初筛=%s | 主编=%s",
                    record.id,
                    record.edition_date,
                    record.document.triage_model,
                    record.document.editor_model,
                )
                rendered_text = format_briefing_text(record, briefing_title=cfg.briefing_title)
                image_path = await self._render_briefing_image(record, cfg, force=force)

                async def _sender(umo: str, text_payload: str) -> bool:
                    return await self._send_briefing_to_umo(umo, image_path, text_payload)

                summary = await self._pipeline.deliver_briefing(
                    record,
                    cfg.target_sessions,
                    _sender,
                    rendered_text,
                    force=force,
                )
                fmt_label = (
                    "杂志长图"
                    if image_path
                    else ("纯文本（图片渲染降级）" if cfg.render_mode == "image" else "纯文本")
                )
                parts = [
                    format_delivery_summary(summary, mode_label=f"测试推送[{fmt_label}]")
                ]
                if poll_results:
                    ok_cnt = sum(1 for r in poll_results if r.ok)
                    parts.append(f"本次拉取：{ok_cnt}/{len(poll_results)} 个信源正常。")
                yield event.plain_result("\n".join(parts))
            except Exception as exc:
                logger.exception("[newswire] /nw test_push 执行失败: %s", exc)
                yield event.plain_result(f"❌ 测试推送失败：{exc}")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @nw.command("push")
    async def cmd_push(self, event: AstrMessageEvent, mode: str = ""):
        """将今日已生成的简报推送至已订阅目标 SID（加 force 忽略防重强推）"""
        await self._ensure_initialized()
        cfg = self._current_config()
        if not cfg.target_sessions:
            yield event.plain_result("⚠️ 尚未配置推送目标会话，请先使用 /nw sub 或在 WebUI 填写 target_sessions。")
            return
        today_str = datetime.fromtimestamp(time.time(), tz=cfg.tzinfo).strftime("%Y-%m-%d")
        record = await self._storage.get_latest_briefing(today_str)
        if record is None:
            yield event.plain_result(
                f"⚠️ 今日（{today_str}）尚未生成简报。请先执行 /nw run，或直接用 /nw test_push 一步生成并推送。"
            )
            return
        force = _is_force_flag(mode)
        rendered_text = format_briefing_text(record, briefing_title=cfg.briefing_title)
        image_path = await self._render_briefing_image(record, cfg, force=force)

        async def _sender(umo: str, text_payload: str) -> bool:
            return await self._send_briefing_to_umo(umo, image_path, text_payload)

        summary = await self._pipeline.deliver_briefing(
            record,
            cfg.target_sessions,
            _sender,
            rendered_text,
            force=force,
        )
        fmt_label = (
            "杂志长图"
            if image_path
            else ("纯文本（图片渲染降级）" if cfg.render_mode == "image" else "纯文本")
        )
        yield event.plain_result(format_delivery_summary(summary, mode_label=f"推送[{fmt_label}]"))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @nw.command("sub")
    async def cmd_sub(self, event: AstrMessageEvent):
        """将当前会话加入每日简报推送列表（同步至 WebUI 配置）"""
        await self._ensure_initialized()
        cfg = self._current_config()
        umo = event.unified_msg_origin
        if umo in cfg.target_sessions:
            yield event.plain_result(f"ℹ️ 当前会话已在推送列表中（共 {len(cfg.target_sessions)} 个目标）。")
            return
        updated = [*cfg.target_sessions, umo]
        self._save_target_sessions(updated)
        yield event.plain_result(
            f"✅ 已将当前会话加入每日简报推送列表（已同步至配置，共 {len(updated)} 个目标）。"
        )

    @filter.permission_type(filter.PermissionType.ADMIN)
    @nw.command("unsub")
    async def cmd_unsub(self, event: AstrMessageEvent):
        """将当前会话移出每日简报推送列表（同步至 WebUI 配置）"""
        await self._ensure_initialized()
        cfg = self._current_config()
        umo = event.unified_msg_origin
        if umo not in cfg.target_sessions:
            yield event.plain_result("ℹ️ 当前会话不在推送列表中。")
            return
        updated = [s for s in cfg.target_sessions if s != umo]
        self._save_target_sessions(updated)
        yield event.plain_result(
            f"✅ 已将当前会话移出推送列表（已同步至配置，剩余 {len(updated)} 个目标）。"
        )
