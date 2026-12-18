"""主对话第一跳 Gemini：每轮恰好一次、带代理、失败回落网关一次。

免费档硬限 **5 次/分钟**，所以「每轮只调 1 次」不是优化目标而是硬约束：多一次就
是群聊卡死。这个文件里最重要的一条是 `test_tool_turn_makes_exactly_one_gemini_call`
——它按 URL 数次数，不数代码路径。
"""
from __future__ import annotations

import logging

import pytest
import requests

import ai_metrics
import ai_proxy
import ai_server
import gemini_provider
from ai_server import AiServer, quick_chat
from config import Config

GEMINI_HOST = "generativelanguage.googleapis.com"


class FakeResponse:
    def __init__(self, data=None, *, status_code=200, text=""):
        self.data = data
        self.status_code = status_code
        self.text = text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(response=self)

    def json(self):
        return self.data


class HttpCalls:
    """记录 `requests.post` 的调用，并按 URL 子串返回预设结果。

    Gemini 和 quick_chat 走的是同一个 `requests` 模块，所以只装一个记录器，
    次数断言天然覆盖「有没有别的路径也在打 Gemini」。
    """

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.responses: dict[str, object] = {}

    def __call__(self, url, **kwargs):
        self.calls.append((url, kwargs))
        for needle, value in self.responses.items():
            if needle in url:
                if isinstance(value, Exception):
                    raise value
                return value
        raise AssertionError(f"这次请求不在预设里：{url}")

    def count(self, needle: str) -> int:
        return sum(1 for url, _ in self.calls if needle in url)


class GatewaySession:
    """主对话网关那条路（`AiServer._create_session`）。"""

    def __init__(self, response=None):
        self.response = response
        self.calls: list[tuple[str, dict]] = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.response


def _message(content="", *, tool_calls=None):
    payload = {"role": "assistant", "content": content}
    if tool_calls is not None:
        payload["tool_calls"] = tool_calls
    return FakeResponse({"choices": [{"message": payload}]})


def _tool_calls(name="get_random_music"):
    return [{
        "id": "call_1", "type": "function",
        "function": {"name": name, "arguments": "{}"},
    }]


@pytest.fixture()
def records(monkeypatch):
    captured: list[dict] = []
    monkeypatch.setattr(ai_metrics, "record", lambda **kw: captured.append(kw))
    return captured


@pytest.fixture()
def gemini_on(monkeypatch):
    monkeypatch.setattr(Config, "GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setattr(
        Config, "GEMINI_BASE_URL",
        "https://generativelanguage.googleapis.com/v1beta/openai",
    )
    monkeypatch.setattr(Config, "GEMINI_MODEL", "gemini-4-helium")
    monkeypatch.setattr(Config, "GEMINI_EFFORT", "low")


@pytest.fixture()
def http(monkeypatch):
    recorder = HttpCalls()
    monkeypatch.setattr(ai_server.requests, "post", recorder)
    return recorder


def _ai(**kwargs):
    kwargs.setdefault("thinking_type", "enabled")
    return AiServer("你是桐子", "在吗", [], [{"type": "function"}], **kwargs)


# ── 代理：只有 Google 出境 ─────────────────────────────────────

def test_only_google_hosts_use_the_proxy(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROXY", "http://proxy:7890")
    google = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    assert ai_proxy.for_url(google) == {"https": "http://proxy:7890"}
    # 网关、DeepSeek 官方、QQ 图片 CDN：全部直连
    assert ai_proxy.for_url("https://api.deepseek.com/chat/completions") is None
    assert ai_proxy.for_url(
        "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1/chat/completions"
    ) is None
    assert ai_proxy.for_url("https://multimedia.nt.qq.com.cn/download/x.jpg") is None


def test_empty_proxy_means_direct(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROXY", "")
    url = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    assert ai_proxy.for_url(url) is None


def test_proxy_default_is_the_compose_service_not_the_host_gateway():
    """`172.18.0.1` 换网络就失效，还绑死宿主机那套 mihomo。"""
    assert Config.AI_PROXY == "http://proxy:7890"


# ── 第一跳：Gemini，带代理 ─────────────────────────────────────

def test_main_chat_first_hop_is_gemini_and_goes_through_the_proxy(
    gemini_on, http
):
    http.responses[GEMINI_HOST] = _message("在的呀")
    ai = _ai()
    # 首跳成功时不该有任何网关请求
    ai._create_session = lambda: pytest.fail("首跳成功时不应该打网关")
    ai.ai_request()

    assert http.count(GEMINI_HOST) == 1
    url, kwargs = http.calls[0]
    assert url == f"https://{GEMINI_HOST}/v1beta/openai/chat/completions"
    assert kwargs["proxies"] == {"https": Config.AI_PROXY}
    body = kwargs["json"]
    assert body["model"] == "gemini-4-helium"
    # 主对话是「发给群里的字」：思考开、档位 low，且只发官方的 reasoning_effort
    assert body["reasoning_effort"] == "low"
    assert "thinking" not in body
    assert body["tools"] == [{"type": "function"}]
    assert ai.ai_text == "在的呀"
    assert ai.first_hop == "gemini"


def test_gateway_turn_sends_no_proxy(gemini_on, http, monkeypatch):
    """Gemini 不可用时整轮走网关：不带 `proxies`（直连）。"""
    monkeypatch.setattr(Config, "GEMINI_API_KEY", "")
    session = GatewaySession(_message("网关说的"))
    monkeypatch.setattr(AiServer, "_create_session", staticmethod(lambda: session))
    ai = _ai()
    ai.ai_request()

    assert http.count(GEMINI_HOST) == 0
    url, kwargs = session.calls[0]
    assert url == Config.AI_BASE_URL
    assert not kwargs.get("proxies")
    assert ai.ai_text == "网关说的"


def test_background_jobs_never_touch_gemini(gemini_on, http):
    """判官 / 画像 / 记忆 / 摘要都走 AI_BASE_URL 那个网关。"""
    http.responses[Config.AI_BASE_URL] = _message("判官结果")
    assert quick_chat("系统", "用户", thinking=False) == "判官结果"
    assert http.count(GEMINI_HOST) == 0
    url, kwargs = http.calls[0]
    assert url == Config.AI_BASE_URL
    assert not kwargs.get("proxies")


# ── 核心验收：一个带工具的回合只调 1 次 Gemini ─────────────────

def test_tool_turn_makes_exactly_one_gemini_call(gemini_on, http, monkeypatch):
    """content 和 tool_calls 在同一条响应里：执行工具后直接用那段 content。

    再问一次就是第二次请求——这条断言按 URL 数次数，是这次改动的核心验收。
    """
    tcs = _tool_calls()
    http.responses[GEMINI_HOST] = _message("给你点了一首～", tool_calls=tcs)
    session = GatewaySession(_message("不该出现的第二次请求"))
    monkeypatch.setattr(AiServer, "_create_session", staticmethod(lambda: session))

    ai = _ai()
    ai.ai_request()
    ai.add_tool_result("call_1", '{"ok": true}')
    ai.follow_up_request(tcs)

    assert http.count(GEMINI_HOST) == 1
    assert session.calls == []          # 工具回合没有第二次请求
    assert ai.gemini_calls == 1
    assert ai.ai_text == "给你点了一首～"


def test_tool_turn_without_content_asks_the_gateway_for_one_sentence(
    gemini_on, http, monkeypatch, caplog
):
    """工具确实需要额外措辞、而响应里没有 content —— 这时才落网关补一句。"""
    tcs = _tool_calls()
    http.responses[GEMINI_HOST] = _message("", tool_calls=tcs)
    session = GatewaySession(_message("歌在队列里啦"))
    monkeypatch.setattr(AiServer, "_create_session", staticmethod(lambda: session))

    ai = _ai()
    with caplog.at_level(logging.INFO):
        ai.ai_request()
        ai.add_tool_result("call_1", '{"ok": true}')
        ai.follow_up_request(tcs)

    assert http.count(GEMINI_HOST) == 1     # 仍然只有一次 Gemini
    assert len(session.calls) == 1          # 只补一句，不循环
    assert session.calls[0][0] == Config.AI_BASE_URL
    assert ai.ai_text == "歌在队列里啦"
    assert "followup_provider=background" in caplog.text


def test_the_counter_is_per_turn_not_per_process(gemini_on, http):
    http.responses[GEMINI_HOST] = _message("第一轮")
    ai = _ai()
    ai.ai_request()
    assert ai.gemini_calls == 1
    ai.ai_request()                          # 下一轮重新计数
    assert ai.gemini_calls == 1
    assert http.count(GEMINI_HOST) == 2      # 两轮共两次，每轮一次


def test_second_call_in_the_same_turn_is_refused(gemini_on, http):
    """不变量写在代码里：计数已经为 1 时直接拒绝，不发请求。"""
    http.responses[GEMINI_HOST] = _message("在")
    ai = _ai()
    first, error = gemini_provider.request(ai)
    second, second_error = gemini_provider.request(ai)
    assert error == "" and first["content"] == "在"
    assert second == {} and second_error == "already_called"
    assert http.count(GEMINI_HOST) == 1


# ── 回落链：429 / 503 / 超时 / 空 content ─────────────────────

@pytest.mark.parametrize("failure", [
    pytest.param(FakeResponse({"error": "rate limited"}, status_code=429), id="429"),
    pytest.param(FakeResponse({"error": "unavailable"}, status_code=503), id="503"),
    pytest.param(requests.Timeout("slow"), id="timeout"),
    pytest.param(_message(""), id="empty-content"),
])
def test_gemini_failure_falls_back_to_the_gateway_for_that_turn(
    failure, gemini_on, http, monkeypatch, records, caplog
):
    """用户不该看到报错：这一轮改用新后端重发一次。"""
    http.responses[GEMINI_HOST] = failure
    session = GatewaySession(_message("网关补上的回复"))
    monkeypatch.setattr(AiServer, "_create_session", staticmethod(lambda: session))

    ai = _ai()
    with caplog.at_level(logging.WARNING):
        ai.ai_request()

    assert http.count(GEMINI_HOST) == 1        # 失败也不重试 Gemini
    assert len(session.calls) == 1             # 网关重发一次
    assert ai.ai_text == "网关补上的回复"
    assert ai.first_hop == "gateway"
    assert "provider_fallback=gemini→background" in caplog.text

    gemini_records = [r for r in records if r.get("provider") == "gemini"]
    assert gemini_records and gemini_records[0]["success"] is False
    assert gemini_records[0]["error"]          # 错误类型落进 metrics，不是空串


def test_gemini_is_off_without_a_key(gemini_on, http, monkeypatch):
    monkeypatch.setattr(Config, "GEMINI_API_KEY", "")
    assert gemini_provider.available() is False
    session = GatewaySession(_message("还是网关"))
    monkeypatch.setattr(AiServer, "_create_session", staticmethod(lambda: session))
    ai = _ai()
    ai.ai_request()
    assert http.count(GEMINI_HOST) == 0
    assert ai.ai_text == "还是网关"
