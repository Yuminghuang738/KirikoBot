"""余额能力位：接口按「当前落点能不能查余额」给字段，前端据此隐藏/报错。

`/status.balance`（bool）与 `/api/balance.supported`（bool）是同一个判定的两种
消费方式：前者决定入口要不要显示，后者兜住直接请求。切到没有余额接口的后端时
不能去打别家的接口——那样返回的是别家的真实余额，等于给用户看假数据。
"""
from __future__ import annotations

import base64

import ai_capabilities
import main
from config import Config


def _client():
    """面板开了 Basic Auth，测试客户端要带上凭证（同 test_dashboard_api_contract）。"""
    import dashboard_auth

    password = dashboard_auth._load_password()
    token = base64.b64encode(
        f"{Config.DASHBOARD_USER}:{password}".encode()
    ).decode()
    client = main.app.test_client()
    client.environ_base["HTTP_AUTHORIZATION"] = f"Basic {token}"
    return client


def test_status_reports_balance_false_when_backend_has_no_balance_api(monkeypatch):
    monkeypatch.setattr(ai_capabilities, "current", lambda: ai_capabilities.ANTIGRAVITY)
    payload = _client().get("/status").get_json()
    assert payload["balance"] is False


def test_status_reports_balance_true_on_the_default_backend(monkeypatch):
    monkeypatch.setattr(ai_capabilities, "current", lambda: ai_capabilities.DEEPSEEK)
    payload = _client().get("/status").get_json()
    assert payload["balance"] is True


def test_balance_endpoint_says_unsupported_instead_of_querying(monkeypatch):
    monkeypatch.setattr(ai_capabilities, "current", lambda: ai_capabilities.ANTIGRAVITY)

    def boom():
        raise AssertionError("不支持余额的后端不该去查余额")

    monkeypatch.setattr(main.balance_service, "get_balance", boom)

    resp = _client().get("/api/balance")
    body = resp.get_json()
    assert resp.status_code == 200
    assert body["ok"] is False
    assert body["supported"] is False
    assert isinstance(body["error"], str) and body["error"]


def test_balance_endpoint_passes_through_and_marks_supported(monkeypatch):
    monkeypatch.setattr(ai_capabilities, "current", lambda: ai_capabilities.DEEPSEEK)
    monkeypatch.setattr(
        main.balance_service, "get_balance",
        lambda: {"ok": True, "balance": 12.3, "currency": "CNY"},
    )
    body = _client().get("/api/balance").get_json()
    assert body["ok"] is True
    assert body["supported"] is True
    assert body["balance"] == 12.3
