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


# ── filter_tools：模型看不到就调不了 ──────────────────────
# 光声明 supports_balance 没有消费者，等于没声明：切到没有余额接口的后端后，
# 模型照样调 check_balance，查回来的是另一家的余额。

def _tool(name: str) -> dict:
    return {"type": "function", "function": {"name": name, "parameters": {}}}


def test_balance_tool_is_dropped_when_backend_has_no_balance(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROVIDER", "antigravity")
    _fake_available(monkeypatch, True)

    names = [t["function"]["name"] for t in ai_capabilities.filter_tools(
        [_tool("check_balance"), _tool("tarot"), _tool("send_file")]
    )]
    assert names == ["tarot", "send_file"]


def test_balance_tool_survives_on_the_default_backend(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROVIDER", "deepseek")
    _fake_available(monkeypatch, False)

    names = [t["function"]["name"] for t in ai_capabilities.filter_tools(
        [_tool("check_balance"), _tool("tarot")]
    )]
    assert names == ["check_balance", "tarot"]


def test_fallback_backend_keeps_the_balance_tool(monkeypatch):
    """开关是 antigravity 但实际回落 deepseek：余额查询是真的能用的。"""
    monkeypatch.setattr(Config, "AI_PROVIDER", "antigravity")
    _fake_available(monkeypatch, False)

    assert ai_capabilities.tool_allowed("check_balance") is True


def test_tools_without_a_declared_requirement_are_always_allowed(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROVIDER", "antigravity")
    _fake_available(monkeypatch, True)

    assert ai_capabilities.tool_allowed("send_file") is True
    assert ai_capabilities.tool_allowed("tarot") is True


def test_filter_tools_keeps_order(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROVIDER", "antigravity")
    _fake_available(monkeypatch, True)

    order = ["a", "check_balance", "b", "c"]
    names = [t["function"]["name"] for t in ai_capabilities.filter_tools(
        [_tool(n) for n in order]
    )]
    assert names == ["a", "b", "c"]


# ── SDK 导入失败不再永久缓存：装好依赖不用重启 ─────────────

def _reset_sdk_state(monkeypatch, retry_after: float) -> None:
    import antigravity_provider as ag
    monkeypatch.setattr(ag, "_SDK_LOADED", False)
    monkeypatch.setattr(ag, "_SDK_CACHE", None)
    monkeypatch.setattr(ag, "_SDK_LAST_TRY", 0.0)
    monkeypatch.setattr(Config, "ANTIGRAVITY_SDK_RETRY", retry_after)


def test_sdk_import_failure_is_retried_without_restart(monkeypatch):
    """首次导入失败、之后装好 → 不重启也能切过去（原来会缓存一辈子）。"""
    import antigravity_provider as ag
    _reset_sdk_state(monkeypatch, retry_after=0.0)

    fake_sdk = {"Agent": object()}
    calls = {"n": 0}

    def fake_import():
        calls["n"] += 1
        return None if calls["n"] == 1 else fake_sdk

    monkeypatch.setattr(ag, "_import_sdk", fake_import)

    assert ag._load_sdk() is None
    assert ag._load_sdk() is fake_sdk
    assert calls["n"] == 2


def test_sdk_retry_respects_the_ttl(monkeypatch):
    """TTL 内不重复尝试，别每条消息都去 import 一次。"""
    import antigravity_provider as ag
    _reset_sdk_state(monkeypatch, retry_after=60.0)

    calls = {"n": 0}

    def fake_import():
        calls["n"] += 1
        return None

    monkeypatch.setattr(ag, "_import_sdk", fake_import)

    assert ag._load_sdk() is None
    assert ag._load_sdk() is None
    assert calls["n"] == 1


def test_provider_switches_over_after_late_sdk_install(monkeypatch):
    """端到端：开关开着、key 在、包晚一步装上 → provider_label 自己翻过去。"""
    import antigravity_provider as ag
    _reset_sdk_state(monkeypatch, retry_after=0.0)
    monkeypatch.setattr(Config, "AI_PROVIDER", "antigravity")
    monkeypatch.setattr(Config, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(ag, "_WEDGED", False)

    fake_sdk = {"Agent": object()}
    calls = {"n": 0}

    def fake_import():
        calls["n"] += 1
        return None if calls["n"] == 1 else fake_sdk

    monkeypatch.setattr(ag, "_import_sdk", fake_import)

    assert ag.provider_label() == "deepseek"
    assert ag.provider_label() == "antigravity"


def _capture_quick_chat(monkeypatch) -> dict:
    """拦住 HTTP 请求，返回被捕获的 payload。"""
    seen: dict = {}

    class _Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": "ok"}}]}

    def fake_post(url, **kwargs):
        seen["url"] = url
        seen["payload"] = kwargs["json"]
        return _Resp()

    monkeypatch.setattr(ai_server.requests, "post", fake_post)
    monkeypatch.setattr(ai_server.ai_metrics, "record", lambda **kw: None)
    return seen


# ── F1 的接线：模型真正拿到的 schema 有没有被筛过 ──────────
# 只测 filter_tools() 本身证明不了闸门在岗：把 main._enabled_tools() 里那行
# filter_tools(...) 拆掉，功能测试全绿，等于闸门失效也没人知道。

def test_enabled_tools_drops_balance_when_backend_cannot_serve_it(monkeypatch):
    import main

    monkeypatch.setattr(Config, "AI_PROVIDER", "antigravity")
    _fake_available(monkeypatch, True)

    names = [t["function"]["name"] for t in main._enabled_tools()]
    assert "check_balance" not in names


def test_enabled_tools_keeps_balance_on_the_default_backend(monkeypatch):
    import main

    monkeypatch.setattr(Config, "AI_PROVIDER", "deepseek")
    _fake_available(monkeypatch, False)

    names = [t["function"]["name"] for t in main._enabled_tools()]
    assert "check_balance" in names


# ── B：AI_PROVIDER=openai 与「按实际落点推导能力」───────────

def test_openai_provider_declares_conservative_capabilities(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROVIDER", "openai")
    caps = ai_capabilities.current()
    assert caps.name == "openai"
    # 没有 DeepSeek 的 thinking 方言、没有余额接口、不回传 reasoning_content
    assert caps.supports_thinking_toggle is False
    assert caps.supports_balance is False
    assert caps.supports_reasoning_passthrough is False
    assert caps.supports_reasoning_effort is True
    assert caps.reasoning_off_value is None


def test_openai_never_receives_the_thinking_dialect(monkeypatch):
    """严格实现的网关收到厂商私有 thinking 字段会 400，所以一个字节都不能发。"""
    monkeypatch.setattr(Config, "AI_PROVIDER", "openai")
    seen = _capture_quick_chat(monkeypatch)

    ai_server.quick_chat("sys", "user", thinking=True)

    assert "thinking" not in seen["payload"]
    assert seen["payload"]["reasoning_effort"] == Config.AI_REASONING_EFFORT


def test_openai_off_sends_no_reasoning_field(monkeypatch):
    """reasoning_off_value=None 时「关」就是整个省略，退回服务端默认档。"""
    monkeypatch.setattr(Config, "AI_PROVIDER", "openai")
    seen = _capture_quick_chat(monkeypatch)

    ai_server.quick_chat("sys", "user")   # thinking=False

    assert "thinking" not in seen["payload"]
    assert "reasoning_effort" not in seen["payload"]


def test_reasoning_off_value_is_used_when_declared(monkeypatch):
    """声明了具体「关」值就发它——将来验过 DeepSeek 认 "none" 才用得上。"""
    caps = ai_capabilities.Capabilities(
        name="strict-openai", supports_thinking_toggle=False,
        supports_reasoning_effort=True, reasoning_off_value="none",
    )
    monkeypatch.setattr(ai_capabilities, "current", lambda: caps)
    seen = _capture_quick_chat(monkeypatch)

    ai_server.quick_chat("sys", "user")

    assert seen["payload"]["reasoning_effort"] == "none"


def test_base_url_pointing_elsewhere_degrades_deepseek_capabilities(monkeypatch):
    """名字还叫 deepseek、地址已经指向别家网关 → 不能沿用私有的 thinking/余额。"""
    monkeypatch.setattr(Config, "AI_PROVIDER", "deepseek")
    monkeypatch.setattr(Config, "AI_BASE_URL", "https://openrouter.ai/api/v1/chat/completions")

    caps = ai_capabilities.current()
    assert caps.name == "openai"
    assert caps.supports_balance is False


def test_default_deepseek_endpoint_keeps_deepseek_capabilities(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROVIDER", "deepseek")
    monkeypatch.setattr(Config, "AI_BASE_URL", "https://api.deepseek.com/chat/completions")

    caps = ai_capabilities.current()
    assert caps.name == "deepseek"
    assert caps.supports_balance is True
