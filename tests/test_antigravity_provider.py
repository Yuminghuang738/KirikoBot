"""Antigravity provider：不依赖真 SDK、不联网，全部用假的 Agent 验证接线。

重点钉住四件容易悄悄坏掉的事：
1. 内置工具真的关死（`enabled_tools=[]`）且 policies 只放行我们的工具；
2. 我们的 20 个 JSON schema 原样下发给 harness，不被 inspect 重新生成丢枚举；
3. 工具回调仍走 `handler(robot, ai)`，自回工具不会让模型再发一遍；
4. 没 key / 超限 / SDK 缺失时降级，不抛给业务。
"""
from __future__ import annotations

import asyncio
import types
from typing import Any

import pytest

import antigravity_provider as ag
import ai_server
from ai_server import AiServer
from config import Config

# ── 假 SDK ────────────────────────────────────────────────


class FakeUsage:
    prompt_token_count = 100
    cached_content_token_count = 40
    candidates_token_count = 30
    thoughts_token_count = 10


class FakeResponse:
    def __init__(self, text: str, on_text=None):
        self._text = text
        self._on_text = on_text
        self.usage_metadata = FakeUsage()
        self.stop_reason = "COMPLETE"

    async def text(self) -> str:
        return self._text


class FakeAgent:
    """记录构造参数与调用；可在 chat 里模拟一次工具调用。"""

    instances: list["FakeAgent"] = []
    prompts: list[Any] = []
    closed = 0
    reply = "好呀"
    tool_to_call: str | None = None

    def __init__(self, cfg):
        self.cfg = cfg
        FakeAgent.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        type(self).closed += 1
        return False

    async def chat(self, prompt):
        type(self).prompts.append(prompt)
        if self.tool_to_call:
            tool = next(
                t for t in self.cfg.tools if t.__name__ == self.tool_to_call
            )
            call = getattr(tool, "fn", tool)
            reply = call(**getattr(FakeAgent, "tool_args", {}))
            return FakeResponse(getattr(FakeAgent, "reply_after_tool", f"工具说：{reply}"))
        return FakeResponse(self.reply)


class FakeToolWithSchema:
    def __init__(self, fn, input_schema):
        self.fn = fn
        self.input_schema = input_schema
        self.__name__ = fn.__name__
        self.__doc__ = fn.__doc__

    def __call__(self, **kwargs):
        return self.fn(**kwargs)


class FakePolicy:
    def __init__(self, kind, tool=""):
        self.kind = kind
        self.tool = tool

    @staticmethod
    def deny_all():
        return FakePolicy("deny_all", "*")

    @staticmethod
    def allow(name):
        return FakePolicy("allow", name)


class FakeCapabilities:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.enabled_tools = kwargs.get("enabled_tools")


class FakeBudget:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


class FakeImage:
    def __init__(self, data, mime_type, description=None):
        self.data = data
        self.mime_type = mime_type


class FakeConfigClass:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        FakeConfigClass.last = self

    @property
    def system_instructions(self):
        return self.kwargs.get("system_instructions")

    @property
    def tools(self):
        return self.kwargs.get("tools") or []


def _fake_sdk() -> dict[str, Any]:
    return {
        "Agent": FakeAgent,
        "LocalAgentConfig": FakeConfigClass,
        "ToolWithSchema": FakeToolWithSchema,
        "BudgetConfig": FakeBudget,
        "CapabilitiesConfig": FakeCapabilities,
        "Image": FakeImage,
        "ModelTarget": lambda **kw: types.SimpleNamespace(**kw),
        "ModelType": types.SimpleNamespace(TEXT="text"),
        "GeminiAPIEndpoint": lambda **kw: types.SimpleNamespace(**kw),
        "GeminiModelOptions": lambda **kw: types.SimpleNamespace(**kw),
        "ThinkingLevel": types.SimpleNamespace(
            MINIMAL="minimal", LOW="low", MEDIUM="medium",
            HIGH="high", EXTRA_HIGH="xhigh",
        ),
        "policy": FakePolicy,
    }


@pytest.fixture(autouse=True)
def ag_env(monkeypatch):
    """默认打开 antigravity + 有 key + 假 SDK；每个用例自己按需改。"""
    monkeypatch.setattr(Config, "AI_PROVIDER", "antigravity", raising=False)
    monkeypatch.setattr(Config, "GEMINI_API_KEY", "test-key", raising=False)
    monkeypatch.setattr(ag, "_load_sdk", _fake_sdk)
    monkeypatch.setattr(ag, "_WEDGED", False)
    monkeypatch.setattr(ag, "_QUICK_CALLS", [], raising=False)
    FakeAgent.instances = []
    FakeAgent.prompts = []
    FakeAgent.closed = 0
    FakeAgent.reply = "好呀"
    FakeAgent.tool_to_call = None
    yield


def _tool_spec(name="tarot", props=None, required=None):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": "抽塔罗牌",
            "parameters": {
                "type": "object",
                "properties": props or {},
                "required": required or [],
            },
        },
    }


# ── 可用性与降级 ──────────────────────────────────────────


class TestAvailability:
    def test_disabled_when_provider_is_deepseek(self, monkeypatch):
        monkeypatch.setattr(Config, "AI_PROVIDER", "deepseek", raising=False)
        assert ag.enabled() is False
        assert ag.available() is False

    def test_unavailable_without_key(self, monkeypatch):
        monkeypatch.setattr(Config, "GEMINI_API_KEY", "", raising=False)
        assert ag.available() is False

    def test_unavailable_when_sdk_missing(self, monkeypatch):
        monkeypatch.setattr(ag, "_load_sdk", lambda: None)
        assert ag.available() is False

    def test_no_key_falls_back_to_deepseek_without_starting_harness(self, monkeypatch):
        """没 key 时整条 antigravity 路径降级：走旧 HTTP，不起 harness。"""
        monkeypatch.setattr(Config, "GEMINI_API_KEY", "", raising=False)
        seen: dict[str, Any] = {}

        class Resp:
            def raise_for_status(self):
                pass

            def json(self):
                return {"choices": [{"message": {"content": "deepseek 回答"}}]}

        def fake_post(url, **kwargs):
            seen["url"] = url
            return Resp()

        monkeypatch.setattr(ai_server.requests, "post", fake_post)
        assert ai_server.quick_chat("s", "u") == "deepseek 回答"
        assert seen["url"] == Config.DEEPSEEK_API
        assert FakeAgent.instances == [], "没 key 不能起 localharness"

    def test_deepseek_path_still_used_when_disabled(self, monkeypatch):
        monkeypatch.setattr(Config, "AI_PROVIDER", "deepseek", raising=False)
        seen = {}

        class Resp:
            def raise_for_status(self):
                pass

            def json(self):
                return {"choices": [{"message": {"content": " 旧路径 "}}]}

        def fake_post(url, **kwargs):
            seen["url"] = url
            return Resp()

        monkeypatch.setattr(ai_server.requests, "post", fake_post)
        assert ai_server.quick_chat("s", "u") == "旧路径"
        assert seen["url"] == Config.DEEPSEEK_API


# ── quick_chat ────────────────────────────────────────────


class TestQuickChat:
    def test_success_returns_text(self):
        text, usage, error = ag.quick_chat("系统", "问题")
        assert (text, error) == ("好呀", "")
        assert usage["usage"]["prompt_tokens"] == 100

    def test_success_through_ai_server(self):
        assert ai_server.quick_chat("s", "u", source="judge") == "好呀"

    def test_failure_returns_none(self, monkeypatch):
        async def broken(self, prompt):
            raise RuntimeError("boom")

        monkeypatch.setattr(FakeAgent, "chat", broken)
        assert ai_server.quick_chat("s", "u") is None

    def test_hourly_limit_degrades_to_none(self, monkeypatch):
        monkeypatch.setattr(Config, "QUICK_CHAT_HOURLY_LIMIT", 2, raising=False)
        assert ag.quick_chat("s", "u")[0] == "好呀"
        assert ag.quick_chat("s", "u")[0] == "好呀"
        text, _, error = ag.quick_chat("s", "u")
        assert text is None and "上限" in error
        # 业务层表现为「这次没有结果」，不会抛
        assert ai_server.quick_chat("s", "u") is None

    def test_limit_zero_means_unlimited(self, monkeypatch):
        monkeypatch.setattr(Config, "QUICK_CHAT_HOURLY_LIMIT", 0, raising=False)
        for _ in range(5):
            assert ag.quick_chat("s", "u")[0] == "好呀"

    def test_sdk_missing_returns_none(self, monkeypatch):
        monkeypatch.setattr(ag, "_load_sdk", lambda: None)
        assert ag.quick_chat("s", "u")[0] is None


# ── 工具与安全边界 ────────────────────────────────────────


class TestToolLockdown:
    def test_builtin_tools_are_disabled(self):
        sdk = _fake_sdk()
        cfg = ag._build_config(sdk, system_text="s", tools=[], thinking=False)
        caps = cfg.kwargs["capabilities"]
        assert caps.enabled_tools == [], "必须显式空 allowlist，才能摘掉全部内置工具"
        assert caps.kwargs["enable_subagents"] is False

    def test_policies_deny_all_then_allow_only_ours(self):
        sdk = _fake_sdk()
        tool = FakeToolWithSchema(lambda **kw: "ok", _tool_spec()["function"]["parameters"])
        tool.__name__ = "tarot"
        cfg = ag._build_config(sdk, system_text="s", tools=[tool], thinking=False)
        policies = cfg.kwargs["policies"]
        assert policies[0].kind == "deny_all"
        assert [(p.kind, p.tool) for p in policies[1:]] == [("allow", "tarot")]

    def test_workspaces_point_at_temp_not_repo(self):
        sdk = _fake_sdk()
        cfg = ag._build_config(sdk, system_text="s", tools=[], thinking=False)
        workspace = cfg.kwargs["workspaces"][0]
        assert workspace == ag._WORKSPACE_DIR
        assert "/KirikoBot" not in workspace

    def test_schema_is_passed_through_untouched(self):
        spec = _tool_spec(props={
            "category": {"type": "string", "enum": ["可爱", "搞笑"]},
        }, required=["category"])
        sdk = _fake_sdk()
        ai = AiServer("s", "u", tools=[spec])
        ai.bind_tools(object(), {"tarot": lambda robot, ai: None})
        made = ag._make_tool_wrappers(sdk, ai, [spec])
        assert len(made) == 1
        assert made[0].input_schema == spec["function"]["parameters"]
        assert made[0].input_schema["properties"]["category"]["enum"] == ["可爱", "搞笑"]

    def test_unknown_tool_is_not_exposed(self):
        sdk = _fake_sdk()
        ai = AiServer("s", "u", tools=[_tool_spec(name="not_ours")])
        ai.bind_tools(object(), {"tarot": lambda robot, ai: None})
        assert ag._make_tool_wrappers(sdk, ai, [_tool_spec(name="not_ours")]) == []


# ── 主对话与工具循环 ──────────────────────────────────────


class RecordingRobot:
    def __init__(self):
        self.msg = "抽张牌"
        self.user_id = "u1"
        self.group_id = "g1"
        self.user_name = "小明"
        self.msg_type = "group"


class TestMainChat:
    def test_plain_reply_is_formatted(self):
        server = AiServer("系统", "你好", tools=[])
        server.bind_tools(RecordingRobot(), {})
        server.ai_request()
        assert server.ai_text == "好呀"
        assert server.provider_tool_calls == []

    def test_history_is_folded_into_prompt(self):
        server = AiServer(
            "系统", "那在C里呢",
            history_list=[
                {"role": "user", "content": "[11-21 16:13] 指针是啥"},
                {"role": "assistant", "content": "指针是地址"},
            ],
            tools=[],
        )
        server.bind_tools(RecordingRobot(), {})
        server.ai_request()
        prompt = FakeAgent.prompts[-1]
        assert "对方: [11-21 16:13] 指针是啥" in prompt
        assert "Kiriko: 指针是地址" in prompt
        assert "那在C里呢" in prompt
        assert server.system_text not in prompt, "system 走 system_instructions，不重复塞进 prompt"

    def test_tool_runs_through_existing_handler(self):
        robot = RecordingRobot()
        ran: list[str] = []

        def handler(robot_obj, ai):
            ran.append(ai.ai_message["tool_calls"][0]["function"]["name"])
            ai.tool_result_text = "牌面：愚者"
            ai.ai_message = {}

        FakeAgent.tool_to_call = "tarot"
        server = AiServer("系统", "抽张牌", tools=[_tool_spec()])
        server.bind_tools(robot, {"tarot": handler})
        server.ai_request()

        assert ran == ["tarot"]
        assert len(server.provider_tool_calls) == 1
        assert server.provider_tool_calls[0]["function"]["name"] == "tarot"
        assert "愚者" in server.ai_text, "工具结果要回到模型，最终文本含结论"

    def test_tool_arguments_are_json_encoded(self):
        seen: dict[str, str] = {}

        def handler(robot_obj, ai):
            seen["args"] = ai.ai_message["tool_calls"][0]["function"]["arguments"]
            ai.tool_result_text = "ok"

        FakeAgent.tool_to_call = "tarot"
        FakeAgent.tool_args = {"target_name": "小明"}
        server = AiServer("系统", "抽张牌", tools=[_tool_spec(props={
            "target_name": {"type": "string"},
        })])
        server.bind_tools(RecordingRobot(), {"tarot": handler})
        server.ai_request()
        assert '"target_name": "小明"' in seen["args"].replace("'", '"')

    def test_self_contained_tool_suppresses_a_second_reply(self):
        def handler(robot_obj, ai):
            ai.handled_summary = "塔罗牌已发送"
            ai.ai_message = {}

        FakeAgent.tool_to_call = "tarot"
        server = AiServer("系统", "抽张牌", tools=[_tool_spec()])
        server.bind_tools(RecordingRobot(), {"tarot": handler}, {"tarot"})
        server.ai_request()

        assert server.provider_self_contained is True
        assert server.ai_text == "", "自回工具已发过消息，不能再发一条"

    def test_tool_exception_is_reported_not_raised(self):
        def handler(robot_obj, ai):
            raise RuntimeError("炸了")

        FakeAgent.tool_to_call = "tarot"
        server = AiServer("系统", "抽张牌", tools=[_tool_spec()])
        server.bind_tools(RecordingRobot(), {"tarot": handler})
        server.ai_request()
        assert server.ai_text != ""
        assert len(server.provider_tool_calls) == 1

    def test_timeout_maps_to_friendly_text(self, monkeypatch):
        async def slow(self, prompt):
            raise asyncio.TimeoutError()

        monkeypatch.setattr(FakeAgent, "chat", slow)
        server = AiServer("系统", "问题", tools=[])
        server.ai_request()
        assert "思考时间有点长" in server.ai_text

    def test_error_maps_to_friendly_text(self, monkeypatch):
        async def broken(self, prompt):
            raise RuntimeError("model down")

        monkeypatch.setattr(FakeAgent, "chat", broken)
        server = AiServer("系统", "问题", tools=[])
        server.ai_request()
        assert "暂时不可用" in server.ai_text

    def test_follow_up_is_noop_under_provider(self):
        server = AiServer("系统", "问题", tools=[])
        server.ai_request()
        before = server.ai_text
        server.follow_up_request([])
        assert server.ai_text == before

    def test_agent_is_closed_after_each_call(self):
        server = AiServer("系统", "问题", tools=[])
        server.ai_request()
        assert FakeAgent.closed == 1, "必须 async with 退出，否则 harness 子进程泄漏"

    def test_budget_is_applied(self, monkeypatch):
        monkeypatch.setattr(Config, "ANTIGRAVITY_MAX_MODEL_CALLS", 7, raising=False)
        monkeypatch.setattr(Config, "ANTIGRAVITY_MAX_TOOL_CALLS", 3, raising=False)
        server = AiServer("系统", "问题", tools=[])
        server.ai_request()
        budget = FakeConfigClass.last.kwargs["budget_config"]
        assert budget.kwargs == {"max_model_calls": 7, "max_tool_calls": 3}


# ── Vision ───────────────────────────────────────────────


class TestVision:
    def test_image_bytes_are_passed_not_urls(self, monkeypatch):
        monkeypatch.setattr(Config, "VISION_ENABLED", True, raising=False)

        class Resp:
            def raise_for_status(self):
                pass

            def iter_content(self, size):
                yield b"\x89PNG-data"

        monkeypatch.setattr(ai_server.requests, "get", lambda *a, **k: Resp())
        seen: dict[str, Any] = {}

        def fake_vision(data, mime_type, prompt, **kw):
            seen["data"] = data
            seen["mime"] = mime_type
            return "一只猫", {}, ""

        monkeypatch.setattr(ag, "vision", fake_vision)
        result = AiServer.vision_analyze("https://example.com/a.png")
        assert result == "一只猫"
        assert seen["data"] == b"\x89PNG-data"
        assert seen["mime"] == "image/png"

    def test_local_file_uses_its_mime(self, monkeypatch, tmp_path):
        monkeypatch.setattr(Config, "VISION_ENABLED", True, raising=False)
        path = tmp_path / "x.jpg"
        path.write_bytes(b"jpeg-bytes")
        seen: dict[str, str] = {}

        def fake_vision(data, mime_type, prompt, **kw):
            seen["mime"] = mime_type
            return "描述", {}, ""

        monkeypatch.setattr(ag, "vision", fake_vision)
        assert AiServer.vision_analyze(str(path)) == "描述"
        assert seen["mime"] == "image/jpeg"

    def test_failure_returns_none(self, monkeypatch):
        monkeypatch.setattr(Config, "VISION_ENABLED", True, raising=False)
        monkeypatch.setattr(ag, "vision", lambda *a, **k: (None, {}, "boom"))
        assert AiServer.vision_analyze("/etc/hostname") is None


# ── 额度 / 卡死保护 ──────────────────────────────────────


class TestGuards:
    def test_wedged_harness_degrades_without_starting_agents(self, monkeypatch):
        monkeypatch.setattr(ag, "_WEDGED", True)
        before = len(FakeAgent.instances)
        assert ag.available() is False
        assert ag.quick_chat("s", "u")[0] is None
        assert len(FakeAgent.instances) == before

    def test_provider_label_reports_who_runs(self, monkeypatch):
        assert ag.provider_label() == "antigravity"
        monkeypatch.setattr(Config, "GEMINI_API_KEY", "", raising=False)
        assert ag.provider_label() == "deepseek"
        monkeypatch.setattr(Config, "AI_PROVIDER", "deepseek", raising=False)
        assert ag.provider_label() == "deepseek"


# ── 结构性兜底：provider 异常不能穿透业务层 ─────────────


class TestStructuralFallbacks:
    def test_bad_config_is_reported_not_raised(self, monkeypatch):
        """pydantic / mime / 参数校验出错时，业务层只能看到错误文案。"""
        monkeypatch.setattr(
            ag, "_build_config",
            lambda *a, **k: (_ for _ in ()).throw(ValueError("bad mime")),
        )
        text, usage, error = ag.run(system_text="s", prompt="u")
        assert text == "" and usage == {}
        assert "bad mime" in error

    def test_chat_swallows_provider_exception(self, monkeypatch):
        monkeypatch.setattr(
            ag, "_make_tool_wrappers",
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("wrapper boom")),
        )
        server = AiServer("系统", "问题", tools=[])
        server.ai_request()
        assert "暂时不可用" in server.ai_text

    def test_ai_server_wraps_provider_chat_exception(self, monkeypatch):
        def boom(server):
            raise RuntimeError("unexpected")

        monkeypatch.setattr(ag, "chat", boom)
        server = AiServer("系统", "问题", tools=[])
        server.ai_request()
        assert "暂时不可用" in server.ai_text
        assert server.provider_tool_calls == []

    def test_lock_timeout_degrades(self, monkeypatch):
        monkeypatch.setattr(Config, "ANTIGRAVITY_LOCK_WAIT", 1, raising=False)
        ag._AGENT_LOCK.acquire()
        try:
            text, _, error = ag.run(system_text="s", prompt="u")
        finally:
            ag._AGENT_LOCK.release()
        assert text == "" and "正忙" in error

    def test_app_data_dir_is_pinned(self):
        sdk = _fake_sdk()
        cfg = ag._build_config(sdk, system_text="s", tools=[], thinking=False)
        assert cfg.kwargs["app_data_dir"] == ag._APP_DATA_DIR
        assert ag._APP_DATA_DIR.startswith("/tmp/") or "kiriko_ag_app" in ag._APP_DATA_DIR
