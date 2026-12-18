"""能力层：谁在跑、能力算哪一套、降级时业务层收到的参数对不对。

这一组针对三种真实事故：
- 开关开着但没装 SDK / 没 key，请求走 deepseek，能力却算成 antigravity →
  DeepSeek 漏传 `thinking` 默认 high effort（变贵）、reasoning_content 不回传
  （思考开启时 400）；
- 未知 provider 名落到保守档，不能让业务以为它有余额 / 工具能力；
- 启动那行必须说「实际在跑的那个」，不是把开关名当结果打印。
"""
from __future__ import annotations

import ai_capabilities
import ai_server
import antigravity_provider
from config import Config


def _fake_available(monkeypatch, value: bool) -> None:
    monkeypatch.setattr(antigravity_provider, "available", lambda: value)


# ── current()：能力必须跟着「实际那条路」走 ──────────────

def test_deepseek_is_the_default_capability_set(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROVIDER", "deepseek")
    _fake_available(monkeypatch, False)

    caps = ai_capabilities.current()
    assert caps.name == "deepseek"
    assert caps.supports_thinking_toggle is True
    assert caps.supports_reasoning_effort is True
    assert caps.supports_reasoning_passthrough is True
    assert caps.supports_balance is True


def test_antigravity_capability_set_when_it_really_runs(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROVIDER", "antigravity")
    _fake_available(monkeypatch, True)

    caps = ai_capabilities.current()
    assert caps.name == "antigravity"
    # SDK 自己管思考档，不发 HTTP 的 thinking / reasoning_effort；没有余额接口
    assert caps.supports_thinking_toggle is False
    assert caps.supports_reasoning_effort is False
    assert caps.supports_reasoning_passthrough is False
    assert caps.supports_balance is False


def test_antigravity_switch_without_sdk_falls_back_to_deepseek_caps(monkeypatch):
    """Aya ①：开关是 antigravity 但没 key/SDK，请求实际走 deepseek，
    能力必须算 deepseek —— 否则 thinking 漏发变贵、reasoning 不回传 400。"""
    monkeypatch.setattr(Config, "AI_PROVIDER", "antigravity")
    monkeypatch.setattr(Config, "GEMINI_API_KEY", "")
    _fake_available(monkeypatch, False)

    caps = ai_capabilities.current()
    assert caps.name == "deepseek"
    assert caps.supports_thinking_toggle is True


def test_unknown_provider_falls_back_to_deepseek(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROVIDER", "some-gateway")
    _fake_available(monkeypatch, False)

    assert ai_capabilities.for_provider("some-gateway").name == "deepseek"
    assert ai_capabilities.current().name == "deepseek"


# ── 真正的 payload：降级时 thinking 不能丢 ────────────────

class _Resp:
    def raise_for_status(self):
        return None

    def json(self):
        return {"choices": [{"message": {"content": "ok"}}]}


def test_fallback_still_sends_thinking_field(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROVIDER", "antigravity")
    monkeypatch.setattr(Config, "GEMINI_API_KEY", "")
    _fake_available(monkeypatch, False)

    seen: dict = {}

    def fake_post(url, **kwargs):
        seen["url"] = url
        seen["payload"] = kwargs["json"]
        return _Resp()

    monkeypatch.setattr(ai_server.requests, "post", fake_post)
    monkeypatch.setattr(ai_server.ai_metrics, "record", lambda **kw: None)

    assert ai_server.quick_chat("sys", "user", thinking=True) == "ok"
    # 走的是 HTTP 那条路，DeepSeek 需要 thinking 开关，漏了会默认 high effort
    assert seen["payload"]["thinking"] == {"type": "enabled"}
    assert seen["payload"]["reasoning_effort"] == Config.AI_REASONING_EFFORT


def test_antigravity_path_sends_no_thinking_field(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROVIDER", "antigravity")
    _fake_available(monkeypatch, True)
    monkeypatch.setattr(ai_server.ai_metrics, "record", lambda **kw: None)

    seen: dict = {}

    def fake_quick_chat(system, user, **kwargs):
        seen.update(kwargs)
        return "sdk", {}, ""

    monkeypatch.setattr(antigravity_provider, "quick_chat", fake_quick_chat)

    assert ai_server.quick_chat("sys", "user") == "sdk"
    # SDK 侧不拼 HTTP payload，thinking 由 ANTIGRAVITY_THINKING 决定
    assert "payload" not in seen


# ── 启动行：说实际在跑的那个 ─────────────────────────────

def test_startup_line_reports_actual_provider_on_fallback(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROVIDER", "antigravity")
    monkeypatch.setattr(Config, "GEMINI_API_KEY", "")
    _fake_available(monkeypatch, False)

    line = ai_capabilities.startup_line()
    assert line.startswith("AI provider: deepseek")
    assert "回落原因" in line


def test_startup_line_is_quiet_when_deepseek_is_the_choice(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROVIDER", "deepseek")
    _fake_available(monkeypatch, False)

    assert ai_capabilities.startup_line() == "AI provider: deepseek"


def test_startup_line_names_antigravity_when_it_runs(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROVIDER", "antigravity")
    _fake_available(monkeypatch, True)

    line = ai_capabilities.startup_line()
    assert line.startswith("AI provider: antigravity")
    assert Config.ANTIGRAVITY_MODEL in line
