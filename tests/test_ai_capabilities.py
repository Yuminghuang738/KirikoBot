"""能力层：provider 声明、按能力过滤工具、thinking 字段组装、配置名回落到旧变量。

这一层的意义是「业务层只问能力、不问厂商」，所以测试也只看三件事：
1. 每个 provider 声明得对不对；
2. 做不到的工具下不下去了没有；
3. 关思考的那条路径有没有被弄丢（丢了就是静默退回 high，成本翻倍）。
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys

import pytest

import ai_capabilities
import ai_server
from ai_capabilities import Capabilities
from config import Config

APP_DIR = pathlib.Path(__file__).resolve().parents[1] / "KirikoBot"

# 读 Config 一定要在**子进程**里做：config.py 在 import 时求值并 load_dotenv，
# 同进程 reload 会留下一堆拿着旧 Config 类的模块，测出来的东西不可信。
_AI_ENV_KEYS = (
    "AI_BASE_URL", "AI_API_KEY", "AI_MODEL", "AI_REASONING_EFFORT",
    "DEEPSEEK_API", "DEEPSEEK_TOKEN", "DEEPSEEK_MODEL", "DEEPSEEK_REASONING_EFFORT",
)


def _config_in_subprocess(extra_env: dict[str, str]) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in _AI_ENV_KEYS}
    # validate() 要求这几个必填项，不然 import 直接抛错。
    env.setdefault("ROBOT_QQ", "10000")
    env.setdefault("ONEBOT_API", "http://llbot:3000")
    env.setdefault("ONEBOT_TOKEN", "test-token")
    env.update(extra_env)
    code = (
        "import json;from config import Config as C;"
        "print(json.dumps({"
        "'url':C.AI_BASE_URL,'key':C.AI_API_KEY,'model':C.AI_MODEL,"
        "'effort':C.AI_REASONING_EFFORT,"
        "'legacy_url':C.DEEPSEEK_API,'legacy_model':C.DEEPSEEK_MODEL,"
        "'legacy_effort':C.DEEPSEEK_REASONING_EFFORT}))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=APP_DIR, env=env,
        capture_output=True, text=True, timeout=60,
    )
    assert out.returncode == 0, out.stderr[-800:]
    return json.loads(out.stdout.strip().splitlines()[-1])


class TestConfigFallsBackToLegacyNames:
    """线上 .env 只认 DEEPSEEK_*；改名字不能变成部署即断。"""

    def test_legacy_only_still_works(self):
        got = _config_in_subprocess({
            "DEEPSEEK_API": "https://legacy.example/v1/chat",
            "DEEPSEEK_TOKEN": "sk-legacy",
            "DEEPSEEK_MODEL": "legacy-model",
            "DEEPSEEK_REASONING_EFFORT": "high",
        })
        assert got["url"] == "https://legacy.example/v1/chat"
        assert got["key"] == "sk-legacy"
        assert got["model"] == "legacy-model"
        assert got["effort"] == "high"

    def test_new_names_win_over_legacy(self):
        got = _config_in_subprocess({
            "AI_BASE_URL": "https://new.example/v1/chat",
            "AI_API_KEY": "sk-new",
            "AI_MODEL": "new-model",
            "AI_REASONING_EFFORT": "max",
            "DEEPSEEK_API": "https://legacy.example/v1/chat",
            "DEEPSEEK_TOKEN": "sk-legacy",
            "DEEPSEEK_MODEL": "legacy-model",
            "DEEPSEEK_REASONING_EFFORT": "low",
        })
        assert got["url"] == "https://new.example/v1/chat"
        assert got["key"] == "sk-new"
        assert got["model"] == "new-model"
        assert got["effort"] == "max"

    def test_nothing_set_falls_back_to_defaults(self):
        got = _config_in_subprocess({"DEEPSEEK_TOKEN": "sk-only-key"})
        assert got["url"].startswith("https://api.deepseek.com")
        assert got["model"] == "deepseek-flash"
        assert got["effort"] == "low"

    def test_legacy_aliases_mirror_new_names(self):
        got = _config_in_subprocess({
            "AI_BASE_URL": "https://g.example/v1", "AI_API_KEY": "sk-g",
            "AI_MODEL": "g-model", "AI_REASONING_EFFORT": "low",
        })
        assert got["legacy_url"] == got["url"]
        assert got["legacy_model"] == got["model"]
        assert got["legacy_effort"] == got["effort"]

    def test_blank_new_value_counts_as_unset(self):
        """.env 里 `AI_MODEL=""` 不该把模型名变成空串。"""
        got = _config_in_subprocess({
            "AI_MODEL": "   ", "DEEPSEEK_TOKEN": "sk-x", "DEEPSEEK_MODEL": "legacy-model",
        })
        assert got["model"] == "legacy-model"


class TestDeclarations:
    def test_deepseek_has_everything(self):
        caps = ai_capabilities.for_provider("deepseek")
        assert caps.supports_tools and caps.supports_vision
        assert caps.supports_balance
        assert caps.supports_reasoning_passthrough
        assert caps.supports_thinking_toggle

    def test_antigravity_has_no_balance_or_thinking_fields(self):
        caps = ai_capabilities.for_provider("antigravity")
        assert caps.supports_tools and caps.supports_vision
        assert not caps.supports_balance
        # SDK 在进程内管思考档，不发 HTTP 的 thinking / reasoning_effort。
        assert not caps.supports_thinking_toggle
        assert not caps.supports_reasoning_effort
        assert not caps.supports_reasoning_passthrough

    def test_unknown_provider_is_conservative(self):
        caps = ai_capabilities.for_provider("some-new-gateway")
        assert caps.supports_tools
        # 不知道能不能查余额，就当它不能：少给能力只是降级，多给会调错。
        assert not caps.supports_balance
        assert not caps.supports_thinking_toggle

    def test_active_reads_config(self, monkeypatch):
        monkeypatch.setattr(Config, "AI_PROVIDER", "antigravity", raising=False)
        assert ai_capabilities.active().name == "antigravity"
        monkeypatch.setattr(Config, "AI_PROVIDER", "deepseek", raising=False)
        assert ai_capabilities.active().name == "deepseek"


class TestToolFilter:
    def _tools(self):
        return [
            {"type": "function", "function": {"name": "tarot"}},
            {"type": "function", "function": {"name": "check_balance"}},
            {"type": "function", "function": {"name": "send_file"}},
        ]

    def test_keeps_everything_when_supported(self):
        names = [t["function"]["name"] for t in
                 ai_capabilities.filter_tools(self._tools(), ai_capabilities.for_provider("deepseek"))]
        assert names == ["tarot", "check_balance", "send_file"]

    def test_hides_balance_when_unsupported(self):
        names = [t["function"]["name"] for t in
                 ai_capabilities.filter_tools(self._tools(), ai_capabilities.for_provider("antigravity"))]
        assert names == ["tarot", "send_file"]

    def test_order_is_preserved(self):
        caps = ai_capabilities.for_provider("antigravity")
        assert [t["function"]["name"] for t in ai_capabilities.filter_tools(self._tools(), caps)] == [
            "tarot", "send_file",
        ]

    def test_tool_without_declared_requirement_always_passes(self):
        assert ai_capabilities.tool_allowed("tarot", Capabilities(name="x"))


class TestThinkingFields:
    """「关思考」必须真的关掉：reasoning_effort 没有 OFF 档，API 默认 high。"""

    def test_deepseek_disabled_sends_toggle_only(self, monkeypatch):
        monkeypatch.setattr(Config, "AI_PROVIDER", "deepseek", raising=False)
        assert ai_server._thinking_fields(False) == {"thinking": {"type": "disabled"}}

    def test_deepseek_enabled_sends_toggle_and_effort(self, monkeypatch):
        monkeypatch.setattr(Config, "AI_PROVIDER", "deepseek", raising=False)
        fields = ai_server._thinking_fields(True)
        assert fields == {"thinking": {"type": "enabled"},
                          "reasoning_effort": Config.AI_REASONING_EFFORT}

    def test_deepseek_uses_explicit_effort(self, monkeypatch):
        monkeypatch.setattr(Config, "AI_PROVIDER", "deepseek", raising=False)
        assert ai_server._thinking_fields(True, "max")["reasoning_effort"] == "max"

    def test_provider_without_http_thinking_sends_nothing(self, monkeypatch):
        monkeypatch.setattr(Config, "AI_PROVIDER", "antigravity", raising=False)
        assert ai_server._thinking_fields(True) == {}
        assert ai_server._thinking_fields(False) == {}

    def test_reasoning_effort_only_provider(self, monkeypatch):
        """纯 OpenAI 兼容网关：只认 reasoning_effort，没有关闭档。"""
        caps = Capabilities(name="openai-compat", supports_reasoning_effort=True)
        monkeypatch.setattr(ai_capabilities, "active", lambda: caps)
        assert ai_server._thinking_fields(True) == {
            "reasoning_effort": Config.AI_REASONING_EFFORT,
        }
        # 关不掉，只能不下发 —— 这一点写进注释里了，别指望这里能变出 OFF。
        assert ai_server._thinking_fields(False) == {}


# ── 主对话请求体 ────────────────────────────────────────

class _Resp:
    ok = True
    status_code = 200
    text = ""

    def __init__(self, data):
        self._data = data

    def raise_for_status(self):
        return None

    def json(self):
        return self._data


class _Session:
    def __init__(self, data):
        self.bodies: list[dict] = []
        self._data = data

    def post(self, url, **kwargs):
        self.bodies.append(kwargs.get("json") or json.loads(kwargs["data"]))
        return _Resp(self._data)


def _install(monkeypatch, session):
    monkeypatch.setattr(ai_server.AiServer, "_create_session", staticmethod(lambda: session))
    monkeypatch.setattr(ai_server.ai_metrics, "record", lambda **kw: None)
    monkeypatch.setattr(ai_server.ai_capabilities, "active",
                        lambda: ai_capabilities.for_provider(Config.AI_PROVIDER))
    return session


def test_chat_request_carries_thinking_toggle_for_deepseek(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROVIDER", "deepseek", raising=False)
    session = _install(monkeypatch, _Session({"choices": [{"message": {"content": "hi"}}]}))
    ai = ai_server.AiServer("sys", "user", [], [], thinking_type="enabled")
    ai.ai_request()
    body = session.bodies[0]
    assert body["thinking"] == {"type": "enabled"}
    assert body["reasoning_effort"] == Config.AI_REASONING_EFFORT
    assert body["model"] == Config.AI_MODEL


def test_chat_request_on_antigravity_drops_thinking_fields(monkeypatch):
    """antigravity 走 SDK；万一落到 HTTP 分支，也不能带它不认的字段。"""
    monkeypatch.setattr(Config, "AI_PROVIDER", "antigravity", raising=False)
    monkeypatch.setattr(ai_server.antigravity_provider, "available", lambda: False)
    session = _install(monkeypatch, _Session({"choices": [{"message": {"content": "hi"}}]}))
    ai = ai_server.AiServer("sys", "user", [], [], thinking_type="enabled")
    ai.ai_request()
    body = session.bodies[0]
    assert "thinking" not in body
    assert "reasoning_effort" not in body


def test_follow_up_passes_reasoning_back_when_supported(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROVIDER", "deepseek", raising=False)
    monkeypatch.setattr(ai_server.antigravity_provider, "available", lambda: False)
    session = _install(monkeypatch, _Session({"choices": [{"message": {"content": "ok"}}]}))
    ai = ai_server.AiServer("sys", "user", [], [], thinking_type="enabled")
    ai.ai_message = {"content": "", "reasoning_content": "思考过程",
                     "tool_calls": [{"id": "1"}]}
    ai.add_tool_result("1", "结果")
    ai.follow_up_request([{"id": "1"}])
    messages = session.bodies[0]["messages"]
    assistant = [m for m in messages if m["role"] == "assistant"][0]
    assert assistant["reasoning_content"] == "思考过程"


def test_follow_up_omits_reasoning_when_unsupported(monkeypatch):
    """严格厂商多了这个字段会 400，所以按能力决定塞不塞。"""
    monkeypatch.setattr(Config, "AI_PROVIDER", "antigravity", raising=False)
    monkeypatch.setattr(ai_server.antigravity_provider, "available", lambda: False)
    session = _install(monkeypatch, _Session({"choices": [{"message": {"content": "ok"}}]}))
    ai = ai_server.AiServer("sys", "user", [], [], thinking_type="enabled")
    ai.ai_message = {"content": "", "reasoning_content": "思考过程",
                     "tool_calls": [{"id": "1"}]}
    ai.add_tool_result("1", "结果")
    ai.follow_up_request([{"id": "1"}])
    messages = session.bodies[0]["messages"]
    assistant = [m for m in messages if m["role"] == "assistant"][0]
    assert "reasoning_content" not in assistant


def test_vision_skipped_when_provider_cannot_see(monkeypatch):
    monkeypatch.setattr(Config, "VISION_ENABLED", True, raising=False)
    monkeypatch.setattr(ai_server.ai_capabilities, "active",
                        lambda: Capabilities(name="blind", supports_vision=False))
    assert ai_server.AiServer.vision_analyze("/tmp/does-not-matter.png") is None


def test_vision_request_keeps_thinking_off(monkeypatch, tmp_path):
    """识图不需要思考链：留着默认 high 会白烧 token。"""
    monkeypatch.setattr(Config, "AI_PROVIDER", "deepseek", raising=False)
    monkeypatch.setattr(ai_server.antigravity_provider, "available", lambda: False)
    img = tmp_path / "a.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")
    session = _Session({"choices": [{"message": {"content": "一只猫"}}]})
    monkeypatch.setattr(ai_server.AiServer, "_create_session", staticmethod(lambda: session))
    monkeypatch.setattr(ai_server.ai_metrics, "record", lambda **kw: None)
    assert ai_server.AiServer.vision_analyze(str(img)) == "一只猫"
    body = session.bodies[0]
    assert body["thinking"] == {"type": "disabled"}
    assert "reasoning_effort" not in body


# ── 接线 ────────────────────────────────────────────────

def test_main_filters_tools_by_capability():
    """光声明能力没用：schema 不下发，模型才真的调不到。"""
    src = (APP_DIR / "main.py").read_text(encoding="utf-8")
    assert "ai_capabilities.filter_tools" in src
