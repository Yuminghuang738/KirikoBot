"""能力层：谁在跑、能力算哪一套、降级时业务层收到的参数对不对。

这一组针对三种真实事故：
- 开关开着但没装 SDK / 没 key，请求走 deepseek，能力却算成 antigravity →
  漏发 reasoning_effort 会落回默认高档（变贵）、reasoning_content 不回传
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
    assert caps.reasoning_off_value == "none"
    assert caps.supports_reasoning_effort is True
    assert caps.supports_reasoning_passthrough is True
    assert caps.supports_balance is True


def test_antigravity_capability_set_when_it_really_runs(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROVIDER", "antigravity")
    _fake_available(monkeypatch, True)

    caps = ai_capabilities.current()
    assert caps.name == "antigravity"
    # SDK 自己管思考档，不走 HTTP 的 reasoning_effort；没有余额接口
    assert caps.reasoning_off_value is None
    assert caps.supports_reasoning_effort is False
    assert caps.supports_reasoning_passthrough is False
    assert caps.supports_balance is False


def test_antigravity_switch_without_sdk_falls_back_to_deepseek_caps(monkeypatch):
    """Aya ①：开关是 antigravity 但没 key/SDK，请求实际走 deepseek，
    能力必须算 deepseek —— 否则漏发 reasoning_effort 会默认高档变贵、
    不回传 reasoning_content 会 400。"""
    monkeypatch.setattr(Config, "AI_PROVIDER", "antigravity")
    monkeypatch.setattr(Config, "GEMINI_API_KEY", "")
    _fake_available(monkeypatch, False)

    caps = ai_capabilities.current()
    assert caps.name == "deepseek"
    assert caps.reasoning_off_value == "none"


def test_unknown_provider_falls_back_to_deepseek(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROVIDER", "some-gateway")
    _fake_available(monkeypatch, False)

    assert ai_capabilities.for_provider("some-gateway").name == "deepseek"
    assert ai_capabilities.current().name == "deepseek"


# ── 真正的 payload：降级时「关思考」不能丢 ────────────────

class _Resp:
    def raise_for_status(self):
        return None

    def json(self):
        return {"choices": [{"message": {"content": "ok"}}]}


def test_fallback_still_disables_reasoning(monkeypatch):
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
    # 走的是 HTTP 那条路：能力算成 antigravity 的话这里一个参数都不会有，
    # DeepSeek 就会按默认 high 档跑——静默变贵。
    assert "thinking" not in seen["payload"]
    assert seen["payload"]["reasoning_effort"] == Config.AI_REASONING_EFFORT


def test_antigravity_path_sends_no_http_reasoning_field(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROVIDER", "antigravity")
    _fake_available(monkeypatch, True)
    monkeypatch.setattr(ai_server.ai_metrics, "record", lambda **kw: None)

    seen: dict = {}

    def fake_quick_chat(system, user, **kwargs):
        seen.update(kwargs)
        return "sdk", {}, ""

    monkeypatch.setattr(antigravity_provider, "quick_chat", fake_quick_chat)

    assert ai_server.quick_chat("sys", "user") == "sdk"
    # SDK 侧不拼 HTTP payload，思考档由 ANTIGRAVITY_THINKING 决定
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


# ── reasoning_param：思考只有 reasoning_effort 一种表达 ────────────
# DeepSeek 认 "none"（实测等同 thinking:disabled），但 OpenAI 官方认的是
# minimal，还有些网关两个都不认。所以「关」这个值必须是能力声明，不能硬编码；
# 声明成 None 时整个字段省略，绝不能发空字符串——错值不会报错，只会静默按
# 默认档跑，这是换网关时最阴的坑。

def test_reasoning_off_translates_to_the_provider_value():
    out = ai_capabilities.reasoning_param(False, caps=ai_capabilities.DEEPSEEK)
    assert out == {"reasoning_effort": "none"}


def test_reasoning_on_sends_the_configured_effort(monkeypatch):
    monkeypatch.setattr(Config, "AI_REASONING_EFFORT", "high")
    out = ai_capabilities.reasoning_param(True, caps=ai_capabilities.DEEPSEEK)
    assert out == {"reasoning_effort": "high"}


def test_reasoning_on_honours_an_explicit_effort():
    out = ai_capabilities.reasoning_param(
        True, effort="max", caps=ai_capabilities.DEEPSEEK)
    assert out == {"reasoning_effort": "max"}


def test_reasoning_off_is_omitted_when_provider_has_no_off_value():
    caps = ai_capabilities.Capabilities(name="generic", supports_reasoning_effort=True)
    assert ai_capabilities.reasoning_param(False, caps=caps) == {}
    assert ai_capabilities.reasoning_param(True, caps=caps) == {
        "reasoning_effort": Config.AI_REASONING_EFFORT}


def test_reasoning_param_sends_nothing_to_a_provider_without_effort_support():
    caps = ai_capabilities.ANTIGRAVITY
    assert ai_capabilities.reasoning_param(True, caps=caps) == {}
    assert ai_capabilities.reasoning_param(False, caps=caps) == {}


def test_reasoning_off_never_sends_an_empty_string():
    caps = ai_capabilities.Capabilities(name="x", reasoning_off_value="")
    assert ai_capabilities.reasoning_param(False, caps=caps) == {}


def test_unknown_provider_never_receives_a_vendor_private_thinking_field(monkeypatch):
    """切到未知网关时，发出去的 payload 里不能出现 thinking。"""
    monkeypatch.setattr(Config, "AI_PROVIDER", "some-gateway")
    _fake_available(monkeypatch, False)
    monkeypatch.setattr(ai_server.ai_metrics, "record", lambda **kw: None)

    seen: dict = {}

    def fake_post(url, **kwargs):
        seen["payload"] = kwargs["json"]
        return _Resp()

    monkeypatch.setattr(ai_server.requests, "post", fake_post)
    ai_server.quick_chat("sys", "user", thinking=False)

    assert "thinking" not in seen["payload"]
