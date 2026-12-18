"""`AI_PROXY`：只有 Google 端点走代理，DeepSeek 与自建网关永远直连。

线上容器没有公网出口，Gemini 必须过 compose 里的 `proxy` 服务；而 DeepSeek
是回落目标——它要是也跟着代理走，代理一抖就「主路径和兜底一起挂」，机器人
整体失声。这条边界必须由代码保证，不能靠部署时记得改 .env。
"""
from __future__ import annotations

import pytest

import ai_server
import net_proxy
from ai_server import AiServer, quick_chat
from config import Config

GOOGLE = "https://generativelanguage.googleapis.com/v1beta/openai"
DEEPSEEK = "https://api.deepseek.com/chat/completions"
PROXY = "http://proxy:7890"


@pytest.fixture()
def no_metrics(monkeypatch):
    monkeypatch.setattr(ai_server.ai_metrics, "record", lambda **kwargs: None)


@pytest.fixture()
def http_path(monkeypatch):
    """强制走 OpenAI 兼容 HTTP 路径，不被 antigravity SDK 截走。"""
    monkeypatch.setattr(ai_server.antigravity_provider, "available", lambda: False)


class _Response:
    def __init__(self, data=None):
        self.data = data or {"choices": [{"message": {"content": "ok"}}]}

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


def _capture_post(monkeypatch):
    calls: list[tuple[str, dict]] = []

    def fake_post(url, **kwargs):
        calls.append((url, kwargs))
        return _Response()

    monkeypatch.setattr(ai_server.requests, "post", fake_post)
    return calls


class _CaptureSession:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return _Response()


# ── 判定规则 ──────────────────────────────────────────────────────

def test_unset_proxy_means_everything_direct(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROXY", "")
    assert net_proxy.proxies_for(f"{GOOGLE}/chat/completions") is None
    assert net_proxy.request_kwargs(f"{GOOGLE}/chat/completions") == {}


def test_google_endpoint_gets_ai_proxy(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROXY", PROXY)
    assert net_proxy.proxies_for(f"{GOOGLE}/chat/completions") == {
        "http": PROXY, "https": PROXY,
    }


def test_regional_google_endpoints_are_covered_too(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROXY", PROXY)
    url = "https://us-central1-aiplatform.googleapis.com/v1/projects/x"
    assert net_proxy.proxies_for(url) == {"http": PROXY, "https": PROXY}


def test_deepseek_stays_direct_even_when_proxy_is_set(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROXY", PROXY)
    assert net_proxy.proxies_for(DEEPSEEK) is None
    assert net_proxy.request_kwargs(DEEPSEEK) == {}


def test_custom_gateway_stays_direct(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROXY", PROXY)
    assert net_proxy.proxies_for("https://gw.example.com/v1/chat/completions") is None


def test_lookalike_hosts_are_not_google(monkeypatch):
    monkeypatch.setattr(Config, "AI_PROXY", PROXY)
    for url in (
        "https://evilgoogleapis.com/v1",
        "https://googleapis.com.evil.tld/v1",
        "https://generativelanguage.googleapis.com.evil.tld/v1",
    ):
        assert net_proxy.proxies_for(url) is None, url


# ── 接线：三条实际出站路径 ────────────────────────────────────────

def test_quick_chat_routes_google_through_proxy(monkeypatch, no_metrics, http_path):
    calls = _capture_post(monkeypatch)
    monkeypatch.setattr(Config, "AI_BASE_URL", GOOGLE)
    monkeypatch.setattr(Config, "AI_PROXY", PROXY)
    assert quick_chat("s", "u") == "ok"
    url, kwargs = calls[0]
    assert url == f"{GOOGLE}/chat/completions"
    assert kwargs["proxies"] == {"http": PROXY, "https": PROXY}


def test_quick_chat_keeps_deepseek_direct(monkeypatch, no_metrics, http_path):
    calls = _capture_post(monkeypatch)
    monkeypatch.setattr(Config, "AI_BASE_URL", DEEPSEEK)
    monkeypatch.setattr(Config, "AI_PROXY", PROXY)
    assert quick_chat("s", "u") == "ok"
    assert "proxies" not in calls[0][1]


def test_main_chat_uses_proxy_only_for_google(monkeypatch, no_metrics, http_path):
    session = _CaptureSession()
    monkeypatch.setattr(AiServer, "_create_session", staticmethod(lambda: session))
    monkeypatch.setattr(Config, "AI_PROXY", PROXY)

    monkeypatch.setattr(Config, "AI_BASE_URL", GOOGLE)
    AiServer("s", "u").ai_request()
    assert session.calls[0][1]["proxies"] == {"http": PROXY, "https": PROXY}

    direct = _CaptureSession()
    monkeypatch.setattr(AiServer, "_create_session", staticmethod(lambda: direct))
    monkeypatch.setattr(Config, "AI_BASE_URL", DEEPSEEK)
    AiServer("s", "u").ai_request()
    assert "proxies" not in direct.calls[0][1]


def test_vision_uses_proxy_for_google(monkeypatch, no_metrics):
    session = _CaptureSession()
    monkeypatch.setattr(AiServer, "_create_session", staticmethod(lambda: session))
    monkeypatch.setattr(Config, "AI_BASE_URL", GOOGLE)
    monkeypatch.setattr(Config, "AI_PROXY", PROXY)

    # data: URI 不经过下载分支，只验证出站请求本身
    AiServer.vision_analyze("data:image/png;base64,iVBORw0KGgo=", "描述")
    assert session.calls[0][1]["proxies"] == {"http": PROXY, "https": PROXY}
