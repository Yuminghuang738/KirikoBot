"""主对话切 Gemini 的路由验收。

最要紧的一条是 `test_tool_turn_calls_gemini_exactly_once`：免费档硬限 5 次/分钟，
一轮里多打一次不是"慢一点"，是群聊当场卡死。所以它断言的是**请求次数**，不是
文案——文案错了能看出来，多发一次请求只有账单和 429 能看出来。
"""
from __future__ import annotations

import json
import logging

import pytest
import requests

import ai_capabilities
import ai_proxy
import ai_server
import gemini_provider
from ai_server import AiServer, quick_chat
from config import Config

GEMINI_HOST = "generativelanguage.googleapis.com"
GEMINI_URL = f"https://{GEMINI_HOST}/v1beta/openai/chat/completions"
PROXY = "http://proxy:7890"


# ── 替身 ──────────────────────────────────────────────────────

class FakeResponse:
    def __init__(self, data=None, *, status_code=200, text=""):
        self.data = data
        self.status_code = status_code
        self.text = text

    @property
    def ok(self):
        return self.status_code < 400

    def json(self):
        return self.data

    def raise_for_status(self):
        """网关那条路会调它；不实现的话回落测试全变成「未知异常」。"""
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)


def chat_message(content="", tool_calls=None):
    message = {"content": content}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    return {"choices": [{"message": message}]}


TOOL_CALLS = [{
    "id": "call_1",
    "type": "function",
    "function": {"name": "get_weather", "arguments": '{"city":"成都"}'},
}]


class Recorder:
    """按 URL 记账的假 `ai_proxy.post`（Gemini 和 quick_chat 都走它）。"""

    def __init__(self, handler):
        self.handler = handler
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.handler(url, kwargs)

    def count(self, needle: str) -> int:
        return sum(1 for url, _ in self.calls if needle in url)

    @property
    def last(self):
        return self.calls[-1]


class GatewaySession:
    """主对话那条 HTTP 路径用的 session（`_create_session` 的替身）。"""

    def __init__(self, response):
        self.response = response
        self.calls: list[tuple[str, dict]] = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.response


# ── fixtures ─────────────────────────────────────────────────

@pytest.fixture()
def metrics(monkeypatch):
    captured: list[dict] = []
    monkeypatch.setattr(ai_server.ai_metrics, "record", lambda **kw: captured.append(kw))
    return captured


@pytest.fixture()
def gemini_on(monkeypatch):
    """开关 + key 都配好，代理用线上那个 compose 服务名。"""
    monkeypatch.setattr(Config, "AI_PROVIDER", "gemini")
    monkeypatch.setattr(Config, "GEMINI_API_KEY", "gemini-key")
    monkeypatch.setattr(Config, "AI_PROXY", PROXY)


def _server(thinking: str = "enabled") -> AiServer:
    tools = [{
        "type": "function",
        "function": {"name": "get_weather", "parameters": {"type": "object"}},
    }]
    return AiServer("系统提示", "在吗", [], tools,
                    model_type=Config.AI_MODEL, thinking_type=thinking)


# ── 第一跳本身 ───────────────────────────────────────────────

def test_main_chat_first_hop_goes_to_gemini(monkeypatch, metrics, gemini_on):
    recorder = Recorder(lambda url, kw: FakeResponse(chat_message("在的呀")))
    monkeypatch.setattr(ai_proxy, "post", recorder)
    monkeypatch.setattr(AiServer, "_create_session",
                        staticmethod(lambda: pytest.fail("不该走后台")))

    server = _server()
    server.ai_request()

    assert server.ai_text == "在的呀"
    url, kwargs = recorder.last
    assert url == GEMINI_URL
    payload = kwargs["json"]
    assert payload["model"] == Config.GEMINI_MODEL
    # 主对话是发给群里的字：思考开、档位 low，且不下发 DeepSeek 的 thinking 方言
    assert payload["reasoning_effort"] == Config.GEMINI_EFFORT
    assert "thinking" not in payload
    assert payload["tools"] and payload["tool_choice"] == "auto"
    assert [m["provider"] for m in metrics] == ["gemini"]


def test_tool_turn_calls_gemini_exactly_once(monkeypatch, metrics, gemini_on):
    """工具轮：Gemini 只被请求 1 次，工具结果绝不再喂回去。"""
    recorder = Recorder(lambda url, kw: FakeResponse(
        chat_message("我先查一下天气", TOOL_CALLS)))
    monkeypatch.setattr(ai_proxy, "post", recorder)
    gateway = GatewaySession(FakeResponse(chat_message("不该被调用")))
    monkeypatch.setattr(AiServer, "_create_session", staticmethod(lambda: gateway))

    server = _server()
    server.ai_request()
    # main.py 在工具执行完之后会调一次 follow_up_request
    server.add_tool_result("call_1", "晴，26℃")
    server.follow_up_request(TOOL_CALLS)

    assert recorder.count(GEMINI_HOST) == 1
    assert gateway.calls == []
    assert server.ai_text == "我先查一下天气"


def test_tool_turn_without_text_asks_the_background_once(
        monkeypatch, metrics, gemini_on, caplog):
    """Gemini 只给了 tool_calls、没有文本 → 后台补一句，且只补一次。"""
    recorder = Recorder(lambda url, kw: FakeResponse(chat_message("", TOOL_CALLS)))
    monkeypatch.setattr(ai_proxy, "post", recorder)
    gateway = GatewaySession(FakeResponse(chat_message("成都今天晴，26 度")))
    monkeypatch.setattr(AiServer, "_create_session", staticmethod(lambda: gateway))
    caplog.set_level(logging.INFO)

    server = _server()
    server.ai_request()
    server.add_tool_result("call_1", "晴，26℃")
    server.follow_up_request(TOOL_CALLS)

    assert recorder.count(GEMINI_HOST) == 1     # 没有第二次 Gemini
    assert len(gateway.calls) == 1
    assert gateway.calls[0][0] == Config.AI_BASE_URL
    # 补话打的是网关，模型名也必须是网关的——Gemini 成功那轮要是把 model_type
    # 也换了，这里会拿网关没有的模型名去请求（400/404，用户这一轮没回复）
    body = json.loads(gateway.calls[0][1]["data"])
    assert body["model"] == Config.AI_MODEL
    assert server.ai_text == "成都今天晴，26 度"
    assert "followup_provider=background" in caplog.text


def test_followup_declares_inline_when_gemini_already_spoke(
        monkeypatch, metrics, gemini_on, caplog):
    recorder = Recorder(lambda url, kw: FakeResponse(
        chat_message("好的", TOOL_CALLS)))
    monkeypatch.setattr(ai_proxy, "post", recorder)
    monkeypatch.setattr(AiServer, "_create_session",
                        staticmethod(lambda: pytest.fail("不该走后台")))
    caplog.set_level(logging.INFO)

    server = _server()
    server.ai_request()
    server.follow_up_request(TOOL_CALLS)

    assert "followup_provider=gemini(inline)" in caplog.text


# ── 回落链 ───────────────────────────────────────────────────

def _gemini_failure(kind: str):
    def handler(url, kwargs):
        if kind == "429":
            return FakeResponse({"error": "rate limited"}, status_code=429)
        if kind == "503":
            return FakeResponse({"error": "unavailable"}, status_code=503)
        if kind == "timeout":
            raise requests.Timeout("too slow")
        if kind == "empty":
            return FakeResponse(chat_message(""))
        raise AssertionError(kind)
    return handler


@pytest.mark.parametrize("kind,error", [
    ("429", "http_429"),
    ("503", "http_503"),
    ("timeout", "timeout"),
    ("empty", "empty_content"),
])
def test_gemini_failure_falls_back_to_background_once(
        monkeypatch, metrics, gemini_on, caplog, kind, error):
    """失败静默回落后台：用户看到正常回复，日志里留下谁答的、为什么。"""
    recorder = Recorder(_gemini_failure(kind))
    monkeypatch.setattr(ai_proxy, "post", recorder)
    gateway = GatewaySession(FakeResponse(chat_message("后台答的")))
    monkeypatch.setattr(AiServer, "_create_session", staticmethod(lambda: gateway))
    caplog.set_level(logging.INFO)

    server = _server()
    server.ai_request()

    assert recorder.count(GEMINI_HOST) == 1     # 失败也不在 Gemini 上重试
    assert len(gateway.calls) == 1              # 回落后台只重发一次
    assert gateway.calls[0][0] == Config.AI_BASE_URL
    assert server.ai_text == "后台答的"
    assert "provider_fallback=gemini→background" in caplog.text
    assert error in caplog.text
    assert any(m["provider"] == "gemini" and not m["success"] for m in metrics)


# ── 其余 AI 功能仍在后台 ─────────────────────────────────────

def test_background_quick_chat_never_touches_gemini(monkeypatch, metrics, gemini_on):
    recorder = Recorder(lambda url, kw: FakeResponse(chat_message("判官结论")))
    monkeypatch.setattr(ai_proxy, "post", recorder)

    assert quick_chat("sys", "user") == "判官结论"
    url, _ = recorder.last
    assert url == Config.AI_BASE_URL
    assert ai_proxy.for_url(url) is None


def test_vision_still_goes_to_the_background_backend(
        monkeypatch, metrics, gemini_on, tmp_path):
    monkeypatch.setattr(Config, "VISION_ENABLED", True)
    image = tmp_path / "a.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    gateway = GatewaySession(FakeResponse(chat_message("一张图")))
    monkeypatch.setattr(AiServer, "_create_session", staticmethod(lambda: gateway))

    assert AiServer.vision_analyze(str(image), "描述", max_tokens=20) == "一张图"
    url, kwargs = gateway.calls[0]
    assert GEMINI_HOST not in url
    # 视觉必须是 VISION_MODEL，不能跟着 AI_MODEL 走（deepseek 传图会静默返回空）
    assert kwargs["json"]["model"] == Config.VISION_MODEL


# ── 开关与代理 ───────────────────────────────────────────────

def test_gemini_is_off_without_the_switch(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROVIDER", "deepseek")
    monkeypatch.setattr(Config, "GEMINI_API_KEY", "gemini-key")
    assert ai_capabilities.gemini_active() is False


def test_gemini_is_off_without_a_key(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROVIDER", "gemini")
    monkeypatch.setattr(Config, "GEMINI_API_KEY", "")
    assert ai_capabilities.gemini_active() is False


def test_switch_off_keeps_the_gateway_path(monkeypatch, metrics):
    """回滚开关：AI_PROVIDER=deepseek 时行为与接入前一致。"""
    monkeypatch.setattr(Config, "AI_PROVIDER", "deepseek")
    monkeypatch.setattr(Config, "GEMINI_API_KEY", "gemini-key")
    recorder = Recorder(lambda url, kw: pytest.fail("关掉了还打 Gemini"))
    monkeypatch.setattr(ai_proxy, "post", recorder)
    gateway = GatewaySession(FakeResponse(chat_message("老路径")))
    monkeypatch.setattr(AiServer, "_create_session", staticmethod(lambda: gateway))

    server = _server()
    server.ai_request()

    assert recorder.calls == []
    assert server.ai_text == "老路径"


def test_google_endpoints_use_the_proxy(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROXY", PROXY)
    assert ai_proxy.for_url(GEMINI_URL) == {"https": PROXY}


def test_direct_endpoints_never_use_the_proxy(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROXY", PROXY)
    assert ai_proxy.for_url("https://api.deepseek.com/chat/completions") is None
    assert ai_proxy.for_url(
        "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1/chat/completions"
    ) is None
    # 用户运行时发来的图：谁也不知道它是哪个 CDN 的
    assert ai_proxy.for_url("https://multimedia.nt.qq.com.cn/a.jpg") is None


def test_empty_proxy_config_means_direct(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROXY", "")
    assert ai_proxy.for_url(GEMINI_URL) is None


def test_sessions_do_not_read_proxy_env_vars():
    """`trust_env=True` 会把环境里残留的 HTTPS_PROXY 盖到每个请求上。"""
    with ai_proxy.session() as http:
        assert http.trust_env is False
    assert AiServer._create_session().trust_env is False


def test_proxy_default_is_the_compose_service_name():
    """线上只有 compose 网络能解析 proxy；宿主机网关地址换机器就失效。"""
    assert "172.18.0.1" not in Config.AI_PROXY


def test_startup_line_names_the_split(monkeypatch, gemini_on):
    line = ai_capabilities.startup_line()
    assert "gemini" in line and Config.GEMINI_MODEL in line
    assert Config.AI_MODEL in line


# ── 模型归属：记的必须是**实际答话**的那一家 ─────────────────────

def test_gemini_success_records_gemini_as_the_answerer(
        monkeypatch, metrics, gemini_on):
    """Gemini 答的那轮，归属必须是 Gemini + Gemini 的模型名。

    回归的是线上会看到的样子：归属只读 `model_type`（网关模型）时，面板给一条
    Gemini 的回复打上 DS-4.1，直接违反「记录须是实际成功的模型」。
    """
    recorder = Recorder(lambda url, kw: FakeResponse(chat_message("在的呀")))
    monkeypatch.setattr(ai_proxy, "post", recorder)
    monkeypatch.setattr(AiServer, "_create_session",
                        staticmethod(lambda: pytest.fail("不该走后台")))

    server = _server()
    server.ai_request()

    assert (server.answered_provider, server.answered_model) == (
        "gemini", Config.GEMINI_MODEL)
    # `model_type` 只管发出去的请求（后台补话打网关），记账不能借它
    assert server.model_type == Config.AI_MODEL
    assert server.answered_fallback == ""


@pytest.mark.parametrize("kind,error", [
    ("429", "http_429"),
    ("503", "http_503"),
    ("timeout", "timeout"),
    ("empty", "empty_content"),
])
def test_fallback_records_the_gateway_and_why(
        monkeypatch, metrics, gemini_on, kind, error):
    """回落的那轮：归属是**后台**，模型是网关模型，并且记下为什么回落。

    不这么记的话，「Gemini 429 → 网关答话」会被记成 provider=gemini，
    用户的「回落时记网关模型」正好记反。
    """
    recorder = Recorder(_gemini_failure(kind))
    monkeypatch.setattr(ai_proxy, "post", recorder)
    gateway = GatewaySession(FakeResponse(chat_message("后台答的")))
    monkeypatch.setattr(AiServer, "_create_session", staticmethod(lambda: gateway))

    server = _server()
    server.ai_request()

    background = ai_capabilities.background_caps()
    assert server.answered_provider == background.name
    assert server.answered_model == Config.AI_MODEL
    assert server.answered_fallback == f"gemini:{error}"


def test_tool_turn_background_wording_records_the_background(
        monkeypatch, metrics, gemini_on):
    """工具轮由后台补措辞时，归属跟着后台走；Gemini 那条名字不能留着。"""
    recorder = Recorder(lambda url, kw: FakeResponse(chat_message("", TOOL_CALLS)))
    monkeypatch.setattr(ai_proxy, "post", recorder)
    gateway = GatewaySession(FakeResponse(chat_message("成都今天晴，26 度")))
    monkeypatch.setattr(AiServer, "_create_session", staticmethod(lambda: gateway))

    server = _server()
    server.ai_request()
    server.add_tool_result("call_1", "晴，26℃")
    server.follow_up_request(TOOL_CALLS)

    assert server.answered_provider == ai_capabilities.background_caps().name
    assert server.answered_model == Config.AI_MODEL
