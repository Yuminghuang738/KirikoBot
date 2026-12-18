"""能力层：谁在跑、能力算哪一套、降级时业务层收到的参数对不对。

这一组针对三种真实事故：
- 开关开着但没装 SDK / 没 key，请求走 deepseek，能力却算成 antigravity →
  漏发 reasoning_effort 会落回默认高档（变贵）、reasoning_content 不回传
  （思考开启时 400）；
- 未知 provider 名落到保守档，不能让业务以为它有余额 / 工具能力；
- 启动那行必须说「实际在跑的那个」，不是把开关名当结果打印。
"""
from __future__ import annotations

import pytest

import ai_capabilities
import ai_proxy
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

    monkeypatch.setattr(ai_proxy, "post", fake_post)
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

    monkeypatch.setattr(ai_proxy, "post", fake_post)
    ai_server.quick_chat("sys", "user", thinking=False)

    assert "thinking" not in seen["payload"]


# ── 通用 OpenAI 兼容档 ────────────────────────────────────

def test_openai_tier_is_declared():
    caps = ai_capabilities.for_provider("openai")
    assert caps.name == "openai"
    assert caps.supports_tools is True
    # 别家的余额接口形态各异，默认不假设支持
    assert caps.supports_balance is False
    # 不回传 reasoning_content：严格实现会 400
    assert caps.supports_reasoning_passthrough is False


def test_openai_tier_sends_the_measured_reasoning_off_value():
    """通用档发**实测过**的关值 `none`，不是什么都不发。

    这条原来断言「不发任何字段」，线上证明那是错的：网关的思考会吃光
    `max_tokens`，200 + 空 content + success=1，摘要静默丢内容。
    已在本项目网关实测 `none` → 2.21s / reasoning_tokens=0；第三方严格实现未验证。
    """
    caps = ai_capabilities.for_provider("openai")
    assert caps.reasoning_off_value == "none"
    assert ai_capabilities.reasoning_param(False, caps=caps) == {"reasoning_effort": "none"}


def test_openai_tier_still_sends_an_effort_when_thinking_is_wanted(monkeypatch):
    monkeypatch.setattr(Config, "AI_REASONING_EFFORT", "medium")
    caps = ai_capabilities.for_provider("openai")
    assert ai_capabilities.reasoning_param(True, caps=caps) == {"reasoning_effort": "medium"}


def test_switching_to_openai_selects_the_generic_tier(monkeypatch):
    """Aya 核实测：`AI_PROVIDER=openai` 之前仍解析成 deepseek 的能力集。

    这条**必须走 `current()`**——`for_provider("openai")` 只证明表里有这个档，
    证明不了取的时候能取到。上一版就是三条全测 `for_provider()`，表里有、
    装配线上取不到，测试照样绿。
    """
    monkeypatch.setattr(Config, "AI_PROVIDER", "openai")
    _fake_available(monkeypatch, False)

    caps = ai_capabilities.current()
    assert caps.name == "openai"
    assert ai_capabilities.active_provider_name() == "openai"
    assert caps.supports_balance is False
    # 关思考发实测过的 "none"（见 test_openai_tier_sends_the_measured_reasoning_off_value）
    assert caps.reasoning_off_value == "none"
    assert ai_capabilities.reasoning_param(False, caps=caps) == {"reasoning_effort": "none"}


def test_switching_back_to_deepseek_still_uses_the_deepseek_tier(monkeypatch):
    """控制组：切回 deepseek 不能顺手把能力集留在上一家。"""
    monkeypatch.setattr(Config, "AI_PROVIDER", "deepseek")
    _fake_available(monkeypatch, False)

    caps = ai_capabilities.current()
    assert caps.name == "deepseek"
    assert caps.supports_balance is True
    assert caps.reasoning_off_value == "none"


def test_switching_back_to_deepseek_still_selects_deepseek(monkeypatch):
    """反向：把开关拨回 deepseek，`current()` 必须回到 DeepSeek 那档。"""
    monkeypatch.setattr(Config, "AI_PROVIDER", "deepseek")
    _fake_available(monkeypatch, False)

    caps = ai_capabilities.current()
    assert caps.name == "deepseek"
    assert caps.supports_balance is True
    assert caps.reasoning_off_value == "none"


# ── openai 档真的被选中，且它没有 DeepSeek 的私有端点 ──────────

def test_openai_switch_is_actually_selected(monkeypatch):
    """Aya 的复议点：配了 openai 却仍拿到 DeepSeek 的能力集。"""
    monkeypatch.setattr(Config, "AI_PROVIDER", "openai")
    _fake_available(monkeypatch, False)

    caps = ai_capabilities.current()
    assert caps.name == "openai", "AI_PROVIDER=openai 必须选中注册表里的 openai 档"
    assert caps.supports_balance is False


@pytest.mark.parametrize(
    "provider, search_key, visible",
    [
        # Aya 实跑的第四行：主对话切别家 + 搜索已配 → 必须可见。
        # 这一行最要命：用户切了主对话，搜索本来配好了却被藏起来，等于白保。
        ("openai", "sk-search", True),
        ("openai", None, False),
        ("deepseek", "sk-search", True),
        # 反过来也不能白给：provider 支持搜索，但搜索服务没配 key，照样藏。
        ("deepseek", None, False),
    ],
)
def test_search_visibility_follows_the_search_config_not_the_provider(
    monkeypatch, provider, search_key, visible
):
    """搜索的可见性问「搜索配好了吗」，不问「对话后端是哪家」。

    `web_search` 打的是 DeepSeek 的 `/v1/tools/search`，地址和密钥都是独立配置
    的，跟主对话的 provider 无关。挂在能力位上时，切 Gemini 就会把配好的搜索
    一起藏掉（Aya 四行表里的第一行）。
    """
    monkeypatch.setattr(Config, "AI_PROVIDER", provider)
    monkeypatch.setattr(Config, "SEARCH_API_KEY", search_key)
    _fake_available(monkeypatch, False)

    names = [t["function"]["name"] for t in ai_capabilities.filter_tools(
        [_tool("web_search"), _tool("tarot")]
    )]
    assert ("web_search" in names) is visible


def test_balance_visibility_still_follows_the_provider(monkeypatch):
    """两个闸门是独立的：搜索看配置，余额看后端，不能互相带过去。"""
    monkeypatch.setattr(Config, "AI_PROVIDER", "openai")
    monkeypatch.setattr(Config, "SEARCH_API_KEY", "sk-search")
    _fake_available(monkeypatch, False)

    assert ai_capabilities.tool_allowed("web_search") is True
    assert ai_capabilities.tool_allowed("check_balance") is False


# ── 按实际落点推导：名字叫 deepseek、地址已指向别家网关 ───────────

def test_base_url_pointing_elsewhere_degrades_deepseek_capabilities(monkeypatch):
    """`AI_PROVIDER` 不设（默认 deepseek）、地址却指向别家网关时，不能沿用
    DeepSeek 的能力：余额接口是它家私有的，`check_balance` 会拿 A 家的 key
    去查 B 家的余额，给用户看假数据。"""
    monkeypatch.setattr(Config, "AI_PROVIDER", "deepseek")
    _fake_available(monkeypatch, False)
    monkeypatch.setattr(Config, "AI_BASE_URL", "https://openrouter.ai/api/v1/chat/completions")

    caps = ai_capabilities.current()
    assert caps.name == "openai"
    assert caps.supports_balance is False
    assert ai_capabilities.tool_allowed("check_balance") is False
    # 退到通用档后仍然要**真的关掉思考**，否则后台调用会白烧思考 token
    assert ai_capabilities.reasoning_param(False) == {"reasoning_effort": "none"}


def test_default_deepseek_endpoint_keeps_deepseek_capabilities(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROVIDER", "deepseek")
    _fake_available(monkeypatch, False)
    monkeypatch.setattr(Config, "AI_BASE_URL", "https://api.deepseek.com/chat/completions")

    caps = ai_capabilities.current()
    assert caps.name == "deepseek"
    assert caps.supports_balance is True
    assert caps.reasoning_off_value == "none"


# ── 主对话切 Gemini 之后：主对话问 GEMINI，后台仍按网关算 ──────────

def _gemini_on(monkeypatch, *, key: str = "g-key") -> None:
    monkeypatch.setattr(Config, "AI_PROVIDER", "gemini")
    monkeypatch.setattr(Config, "GEMINI_API_KEY", key)


def test_gemini_is_the_current_tier_when_switched_on(monkeypatch):
    """AI_PROVIDER=gemini 时 current() 必须真的返回 GEMINI。

    这条是「声明了但没人问」的回归测试：GEMINI 之前不在 KNOWN 里，current()
    永远解析成 deepseek，能力声明是死代码。
    """
    _gemini_on(monkeypatch)
    caps = ai_capabilities.current()
    assert caps.name == "gemini"
    assert caps.supports_balance is False


def test_gemini_without_a_key_resolves_to_the_gateway(monkeypatch):
    """选了 gemini 却没有 key：请求实际打网关，能力必须跟着实际落点。"""
    _gemini_on(monkeypatch, key="")
    assert ai_capabilities.current().name == "deepseek"


def test_balance_tool_is_hidden_while_gemini_drives_the_chat(monkeypatch):
    """主对话在 Gemini 上时，余额工具不能下发——余额接口是 DeepSeek 的。"""
    _gemini_on(monkeypatch)
    tools = [
        {"function": {"name": "check_balance"}},
        {"function": {"name": "get_weather"}},
    ]
    names = [t["function"]["name"] for t in ai_capabilities.filter_tools(tools)]
    assert "check_balance" not in names
    assert "get_weather" in names


def test_background_jobs_keep_thinking_off_when_chat_moved_to_gemini(monkeypatch):
    """后台（判官/画像/记忆/摘要）仍按网关那套算，关思考必须照样下发。

    丢了「关思考」不会报错，只会让每次判官调用白烧 70+ 思考 token——静默变贵，
    比报错难查得多。所以这条断言看的是**后台那条路的 payload**。
    """
    _gemini_on(monkeypatch)
    captured: dict = {}

    class _Resp:
        status_code = 200

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"choices": [{"message": {"content": "ok"}}]}

    def fake_post(url: str, **kwargs):
        captured["url"] = url
        captured["payload"] = kwargs["json"]
        return _Resp()

    monkeypatch.setattr(ai_proxy, "post", fake_post)
    monkeypatch.setattr(ai_server.ai_metrics, "record", lambda **kwargs: None)

    assert ai_server.quick_chat("系统", "用户", source="judge") == "ok"

    payload = captured["payload"]
    # #117 之后「关思考」的唯一下发方式就是 reasoning_effort 的「关」值；
    # DeepSeek 的 thinking 方言已经删掉，不能再要求它出现。
    assert payload["reasoning_effort"] == "none"
    assert "thinking" not in payload
    assert ai_capabilities.background_caps().name == "deepseek"
    assert captured["url"].endswith("/chat/completions")


def test_background_caps_follow_the_base_url_not_the_switch(monkeypatch):
    """`AI_PROVIDER=gemini` 只决定主对话；后台那条路是不是 DeepSeek 按**地址**判。

    部署配置是「gemini 主对话 + `AI_BASE_URL` 指国内网关」。这里要是因为开关叫
    gemini 就直接返回 DEEPSEEK，`follow_up_request` 会把 `reasoning_content`
    回传给网关——严格实现直接 400，而且只在带工具的那一轮才炸。
    """
    _gemini_on(monkeypatch)

    monkeypatch.setattr(
        Config, "AI_BASE_URL",
        "https://cn-beijing.example.com/compatible-mode/v1",
    )
    caps = ai_capabilities.background_caps()
    assert caps is ai_capabilities.OPENAI_COMPAT
    assert caps.supports_reasoning_passthrough is False
    assert caps.supports_balance is False
    assert ai_capabilities.reasoning_param(False, caps=caps) == {"reasoning_effort": "none"}

    monkeypatch.setattr(
        Config, "AI_BASE_URL",
        "https://api.deepseek.com/chat/completions",
    )
    assert ai_capabilities.background_caps() is ai_capabilities.DEEPSEEK


def test_openai_compat_really_turns_thinking_off():
    """通用兼容档必须有一个**实测过的**关闭值。

    给 `None`（什么都不发）不是保守，是把控制权交给对面默认档：线上网关的思考
    会吃掉 `max_tokens` 预算，200 返回空 content，摘要就这样静默丢了两轮。
    """
    assert ai_capabilities.OPENAI_COMPAT.reasoning_off_value == "none"
    assert ai_capabilities.reasoning_param(
        False, caps=ai_capabilities.OPENAI_COMPAT,
    ) == {"reasoning_effort": "none"}
