"""Offline unit tests for main.py (AstrBot Star entrypoint, Stage 3 html_render, & /nw commands)."""

from __future__ import annotations

import importlib
import io
import logging
import sys
import types
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from newswire.models import BriefingDocument, HeadlineItem, SourcePollResult


class _FakeConfig(dict):
    def __init__(self, initial: dict[str, Any]) -> None:
        super().__init__(initial)
        self.save_count = 0

    def save_config(self, replace_config: dict | None = None, *, indent: int = 2) -> None:
        if replace_config is not None:
            self.clear()
            self.update(replace_config)
        self.save_count += 1


class _FakeMessageChain:
    def __init__(self) -> None:
        self.texts: list[str] = []
        self.images: list[tuple[str, str]] = []

    def message(self, text: str) -> _FakeMessageChain:
        self.texts.append(text)
        return self

    def file_image(self, path: str) -> _FakeMessageChain:
        self.images.append(("file", path))
        return self

    def url_image(self, url: str) -> _FakeMessageChain:
        self.images.append(("url", url))
        return self


class _FakeEvent:
    def __init__(self, umo: str) -> None:
        self.unified_msg_origin = umo

    def plain_result(self, text: str) -> str:
        return text

    def image_result(self, url_or_path: str) -> tuple[str, str]:
        return ("image", url_or_path)


class _FakeContext:
    def __init__(self) -> None:
        self.sent: list[tuple[str, _FakeMessageChain]] = []
        self.llm_calls: list[dict[str, Any]] = []

    async def send_message(self, session: str, message_chain: _FakeMessageChain) -> bool:
        self.sent.append((session, message_chain))
        return True

    async def get_current_chat_provider_id(self, umo: str) -> str:
        return "fallback/provider"

    def get_all_providers(self) -> list[Any]:
        return []

    async def llm_generate(self, *, chat_provider_id: str, prompt: str, system_prompt: str):
        self.llm_calls.append(
            {
                "chat_provider_id": chat_provider_id,
                "prompt": prompt,
                "system_prompt": system_prompt,
            }
        )
        return types.SimpleNamespace(completion_text="{}")


def _install_fake_astrbot(monkeypatch: pytest.MonkeyPatch, data_dir: Path) -> None:
    astrbot_mod = types.ModuleType("astrbot")
    api_mod = types.ModuleType("astrbot.api")
    event_mod = types.ModuleType("astrbot.api.event")
    star_mod = types.ModuleType("astrbot.api.star")

    class _FakeStar:
        def __init__(self, context: Any) -> None:
            self.context = context
            self.html_render_calls: list[dict[str, Any]] = []
            self.html_render_mode: str = "file"

        async def html_render(
            self,
            tmpl: str,
            data: dict[str, Any],
            return_url: bool = True,
            options: dict[str, Any] | None = None,
        ) -> str:
            self.html_render_calls.append(
                {"tmpl": tmpl, "data": data, "return_url": return_url, "options": options}
            )
            if self.html_render_mode == "error":
                raise RuntimeError("remote t2i unavailable")
            out = data_dir / "temp_render.jpg"
            out.parent.mkdir(parents=True, exist_ok=True)
            if self.html_render_mode == "corrupt_json":
                out.write_text(
                    '{"code":1,"message":"render deadline exceeded","data":{}}',
                    encoding="utf-8",
                )
                return str(out)
            buf = io.BytesIO()
            Image.new("RGB", (32, 32), (255, 255, 255)).save(buf, format="JPEG")
            out.write_bytes(buf.getvalue())
            return str(out)

    class _FakeStarTools:
        @staticmethod
        def get_data_dir(plugin_name: str | None = None) -> Path:
            return data_dir

    class _PermissionType:
        ADMIN = "admin"

    class _GroupDecorator:
        def __init__(self, fn: Any) -> None:
            self._fn = fn

        def command(self, name: str):
            def _dec(sub_fn: Any) -> Any:
                sub_fn._test_command_name = name
                return sub_fn

            return _dec

        def __call__(self, *args: Any, **kwargs: Any) -> Any:
            return self._fn(*args, **kwargs)

    def _permission_type(perm: Any):
        def _dec(fn: Any) -> Any:
            fn._test_permission = perm
            return fn

        return _dec

    filter_ns = types.SimpleNamespace(
        PermissionType=_PermissionType,
        permission_type=_permission_type,
        command_group=lambda _name: (lambda fn: _GroupDecorator(fn)),
    )

    api_mod.AstrBotConfig = _FakeConfig
    api_mod.logger = logging.getLogger("test_astrbot")
    event_mod.AstrMessageEvent = _FakeEvent
    event_mod.MessageChain = _FakeMessageChain
    event_mod.filter = filter_ns
    star_mod.Context = _FakeContext
    star_mod.Star = _FakeStar
    star_mod.StarTools = _FakeStarTools

    monkeypatch.setitem(sys.modules, "astrbot", astrbot_mod)
    monkeypatch.setitem(sys.modules, "astrbot.api", api_mod)
    monkeypatch.setitem(sys.modules, "astrbot.api.event", event_mod)
    monkeypatch.setitem(sys.modules, "astrbot.api.star", star_mod)
    sys.modules.pop("main", None)


async def _collect(agen) -> list[Any]:
    return [item async for item in agen]


@pytest.mark.asyncio
async def test_plugin_lifecycle_image_render_fallback_and_commands(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _install_fake_astrbot(monkeypatch, tmp_path / "data")
    plugin_mod = importlib.import_module("main")

    async def _fake_font_css(*args: Any, **kwargs: Any) -> str:
        return "@font-face { font-family: 'Noto Sans SC'; font-weight: 400; }"

    monkeypatch.setattr(plugin_mod, "inline_noto_font_css", _fake_font_css)

    ctx = _FakeContext()
    cfg = _FakeConfig(
        {
            "triage_provider_ids": ["deepseek/deepseek-v4-flash", "backup/triage"],
            "editor_provider_ids": ["weekly_gemini/gemini-3.8-flash", "deepseek/deepseek-v4-flash"],
            "target_sessions": [],
            "render_mode": "image",
            "daily_push_time": "08:30",
        }
    )
    plugin = plugin_mod.NewswirePlugin(ctx, cfg)
    await plugin.initialize()

    try:
        # 1. /nw sub & /nw unsub sync bidirectionally with AstrBotConfig
        ev_group = _FakeEvent("qq:GroupMessage:12345")
        out_sub = await _collect(plugin.cmd_sub(ev_group))
        assert "已将当前会话加入" in out_sub[0]
        assert cfg["target_sessions"] == ["qq:GroupMessage:12345"]
        assert cfg.save_count == 1

        out_sub_dup = await _collect(plugin.cmd_sub(ev_group))
        assert "已在推送列表中" in out_sub_dup[0]
        assert cfg.save_count == 1

        # 2. /nw status shows ordered fallback model chains and render mode
        out_status = await _collect(plugin.cmd_status(ev_group))
        assert "初筛=deepseek/deepseek-v4-flash → backup/triage" in out_status[0]
        assert "主编=weekly_gemini/gemini-3.8-flash → deepseek/deepseek-v4-flash" in out_status[0]
        assert "输出=杂志长图(字号:大)" in out_status[0]
        assert "共 1 个目标会话" in out_status[0]

        # 2b. /nw help is admin-only and lists all subcommands
        assert getattr(plugin_mod.NewswirePlugin.cmd_help, "_test_command_name", None) == "help"
        assert getattr(plugin_mod.NewswirePlugin.cmd_help, "_test_permission", None) == "admin"
        out_help = await _collect(plugin.cmd_help(ev_group))
        for expected in (
            "/nw today",
            "/nw status",
            "/nw help",
            "/nw fetch",
            "/nw run",
            "/nw push",
            "/nw test_push",
            "/nw sub",
            "/nw unsub",
        ):
            assert expected in out_help[0]

        # 3. Persist a real briefing row so rendered_path caching can be verified in SQLite
        sample_doc = BriefingDocument(
            edition_date="2026-11-27",
            overview="测试主线",
            headlines=[
                HeadlineItem(
                    cluster_id=1,
                    category="GPU / 显卡",
                    title="测试显卡发布",
                    summary="这是一条测试头条。",
                    key_specs=["GDDR7"],
                )
            ],
        )
        sample_record = await plugin._storage.save_briefing(
            edition_date="2026-11-27",
            created_ts=1_800_000_000,
            status="ready",
            scanned_count=42,
            passed_count=20,
            document=sample_doc,
            briefed_article_ids=[],
        )

        async def _fake_build(*args: Any, **kwargs: Any):
            return (
                sample_record,
                [SourcePollResult(source_key="guru3d", source_name="Guru3D", ok=True)],
                None,
            )

        monkeypatch.setattr(plugin._pipeline, "build_briefing", _fake_build)

        # 3a. /nw test_push renders via html_render and sends file_image to subscribed group
        ev_webchat = _FakeEvent("webchat:FriendMessage:admin")
        out_tp = await _collect(plugin.cmd_test_push(ev_webchat))
        assert "测试推送[杂志长图]完成" in out_tp[0]
        assert "成功 1" in out_tp[0]
        assert len(plugin.html_render_calls) == 1
        assert len(ctx.sent) == 1
        assert ctx.sent[0][0] == "qq:GroupMessage:12345"
        assert len(ctx.sent[0][1].images) == 1
        assert ctx.sent[0][1].images[0][0] == "file"
        cached_path = Path(ctx.sent[0][1].images[0][1])
        assert cached_path.is_file()
        assert cached_path.name.startswith(f"briefing_{sample_record.id}_")
        assert cached_path.suffix == ".jpg"

        # 3b. /nw run reuses cached rendered image (0 extra html_render calls)
        out_run = await _collect(plugin.cmd_run(ev_webchat))
        assert out_run == [("image", str(cached_path))]
        assert len(plugin.html_render_calls) == 1

        # 3b2. Updating briefing_title or font_size invalidates cache and re-renders
        cfg["briefing_title"] = "DIY 晨报"
        cfg["font_size"] = "medium"
        out_run_new_title = await _collect(plugin.cmd_run(ev_webchat))
        assert out_run_new_title[0][0] == "image"
        assert out_run_new_title[0][1] != str(cached_path)
        assert len(plugin.html_render_calls) == 2
        assert plugin.html_render_calls[-1]["data"]["briefing_title"] == "DIY 晨报"
        assert plugin.html_render_calls[-1]["data"]["fs"]["headline_body"] == "19.5px"

        # 3c. When html_render fails on force re-render, automatically degrades to plain text
        plugin.html_render_mode = "error"
        out_run_fallback = await _collect(plugin.cmd_run(ev_webchat, "force"))
        assert isinstance(out_run_fallback[0], str)
        assert "DIY 晨报" in out_run_fallback[0]
        assert "测试显卡发布" in out_run_fallback[0]

        # 3c2. When html_render writes a JSON error payload into a .jpg file, reject & degrade cleanly
        plugin.html_render_mode = "corrupt_json"
        out_run_corrupt = await _collect(plugin.cmd_run(ev_webchat, "force"))
        assert isinstance(out_run_corrupt[0], str)
        assert "测试显卡发布" in out_run_corrupt[0]

        # 3d. render_mode="text" skips html_render completely
        cfg["render_mode"] = "text"
        before_calls = len(plugin.html_render_calls)
        out_run_text = await _collect(plugin.cmd_run(ev_webchat))
        assert isinstance(out_run_text[0], str)
        assert "测试显卡发布" in out_run_text[0]
        assert len(plugin.html_render_calls) == before_calls

        # 4. /nw unsub removes from config & saves
        out_unsub = await _collect(plugin.cmd_unsub(ev_group))
        assert "已将当前会话移出" in out_unsub[0]
        assert cfg["target_sessions"] == []
        assert cfg.save_count == 2

        # 5. /nw run concurrency guard returns busy notice while lock is held
        await plugin._run_lock.acquire()
        try:
            out_busy = await _collect(plugin.cmd_run(ev_webchat))
            assert "正在运行中" in out_busy[0]
        finally:
            plugin._run_lock.release()

        # 6. Scheduler disables daily push job when daily_push_time is empty
        from newswire.config import NewswireConfig
        from newswire.scheduler import NewswireScheduler

        async def _noop() -> None:
            return None

        sched = NewswireScheduler(NewswireConfig.from_mapping({"daily_push_time": ""}))
        sched.configure(on_poll=_noop, on_daily_push=_noop)
        sched.start()
        try:
            assert sched.next_poll_time() is not None
            assert sched.next_push_time() is None
        finally:
            sched.shutdown()
    finally:
        await plugin.terminate()


def test_plugin_migrates_legacy_single_provider_keys_once(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _install_fake_astrbot(monkeypatch, tmp_path / "data_migrate")
    plugin_mod = importlib.import_module("main")

    ctx = _FakeContext()
    # Simulates AstrBot merging new schema defaults ([]) alongside legacy keys
    cfg = _FakeConfig(
        {
            "triage_provider_id": "command-code/deepseek/deepseek-v4.1-flash",
            "editor_provider_id": "weekly_gemini/gemini-3.8-flash",
            "triage_provider_ids": [],
            "editor_provider_ids": [],
        }
    )
    plugin = plugin_mod.NewswirePlugin(ctx, cfg)
    assert cfg["triage_provider_ids"] == ["command-code/deepseek/deepseek-v4.1-flash"]
    assert cfg["editor_provider_ids"] == ["weekly_gemini/gemini-3.8-flash"]
    assert "triage_provider_id" not in cfg
    assert "editor_provider_id" not in cfg
    assert cfg.save_count == 1
    assert plugin._current_config().triage_provider_ids == [
        "command-code/deepseek/deepseek-v4.1-flash"
    ]
    assert plugin._current_config().editor_provider_ids == [
        "weekly_gemini/gemini-3.8-flash"
    ]
