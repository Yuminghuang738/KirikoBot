"""可替换性：换掉 DeepSeek 凭证或厂商时，必须降级而不是崩。

Aya 的验收口径（2026-12）：`DEEPSEEK_TOKEN` 换假值、`DEEPSEEK_API` 指向假地址，
不能有路径直接抛到用户；`AI_PROVIDER` 关掉时 SDK 缺失也不能炸。

另外钉住一个「静默给错数」的坑：成本统计按 `Config.AI_PRICE_*` 的 DeepSeek
单价算，切到 Gemini 后 token 变了、单价没变，面板会继续显示一个看着合理的
假数字——比功能缺失更危险，因为没人会去质疑它。
"""
from __future__ import annotations

import requests

import ai_server
import web_search
from ai_server import AiServer
from config import Config
from database_manager import DatabaseManager


class _DeadResponse:
    """模拟「连接被拒绝」：requests 会抛 ConnectionError。"""

    def raise_for_status(self):
        raise requests.ConnectionError("connection refused")


def _dead_post(*args, **kwargs):
    raise requests.ConnectionError("connection refused")


class TestDegradeOnDeadCredentials:
    def test_quick_chat_returns_none_on_fake_deepseek_credentials(self, monkeypatch):
        monkeypatch.setattr(Config, "AI_PROVIDER", "deepseek", raising=False)
        monkeypatch.setattr(ai_server.requests, "post", _dead_post)

        assert ai_server.quick_chat("系统", "问题", source="judge") is None

    def test_chat_path_never_raises_on_dead_endpoint(self, monkeypatch):
        monkeypatch.setattr(Config, "AI_PROVIDER", "deepseek", raising=False)

        class Session:
            def post(self, *a, **k):
                raise requests.ConnectionError("connection refused")

        monkeypatch.setattr(AiServer, "_create_session", staticmethod(lambda: Session()))
        server = AiServer("系统", "问题", tools=[])
        server.ai_request()          # 不能抛
        assert "网络连接" in server.ai_text

    def test_web_search_degrades_with_reason_not_exception(self, monkeypatch):
        monkeypatch.setattr(
            web_search.requests, "post",
            lambda *a, **k: (_ for _ in ()).throw(requests.ConnectionError("down")),
        )
        searcher = web_search.WebSearch()
        assert searcher.search_and_fetch("随便搜点什么") == ""
        assert searcher.last_reason != "ok"

    def test_antigravity_without_sdk_falls_back_to_deepseek(self, monkeypatch):
        """开关打开、key 也有，但 SDK 没装：必须回落 deepseek，不抛。"""
        import antigravity_provider as ag

        monkeypatch.setattr(Config, "AI_PROVIDER", "antigravity", raising=False)
        monkeypatch.setattr(Config, "GEMINI_API_KEY", "test-key", raising=False)
        monkeypatch.setattr(ag, "_load_sdk", lambda: None)
        assert ag.available() is False
        assert ag.provider_label() == "deepseek"

        seen: dict[str, str] = {}

        class Resp:
            def raise_for_status(self):
                pass

            def json(self):
                return {"choices": [{"message": {"content": "deepseek 兜底"}}]}

        def fake_post(url, **kwargs):
            seen["url"] = url
            return Resp()

        monkeypatch.setattr(ai_server.requests, "post", fake_post)
        assert ai_server.quick_chat("s", "u") == "deepseek 兜底"
        assert seen["url"] == Config.DEEPSEEK_API


class TestCostIsProviderAware:
    def test_non_deepseek_is_not_priced_with_deepseek_rates(self):
        db = DatabaseManager.__new__(DatabaseManager)   # 纯计算，不碰库
        deepseek = db.estimate_cost_usd(
            cache_hit=1000, cache_miss=1000, output=1000, provider="deepseek",
        )
        gemini = db.estimate_cost_usd(
            cache_hit=1000, cache_miss=1000, output=1000, provider="antigravity",
        )
        assert deepseek > 0
        assert gemini == 0.0, "别的厂商不能套 DeepSeek 的单价"

    def test_empty_provider_is_treated_as_deepseek(self):
        """历史行 provider 为空，当时只有 DeepSeek，照旧计价。"""
        db = DatabaseManager.__new__(DatabaseManager)
        assert db.estimate_cost_usd(cache_hit=0, cache_miss=1_000_000, output=0,
                                    provider="") > 0

    def test_metrics_count_unpriced_calls(self, db):
        db.record_ai_call({
            "source": "chat", "kind": "chat", "model": "deepseek-flash",
            "provider": "deepseek", "prompt_tokens": 1_000_000,
            "completion_tokens": 50,
            "cache_hit_tokens": 0, "cache_miss_tokens": 1_000_000, "latency_ms": 10,
            "success": 1, "utc_hour": 12, "utc_weekday": 2,
        })
        db.record_ai_call({
            "source": "chat", "kind": "chat", "model": "gemini-4-hydrogen",
            "provider": "antigravity", "prompt_tokens": 1_000_000,
            "completion_tokens": 50,
            "cache_hit_tokens": 0, "cache_miss_tokens": 1_000_000, "latency_ms": 10,
            "success": 1, "utc_hour": 12, "utc_weekday": 2,
        })

        metrics = db.get_ai_metrics(hours=24)

        assert metrics["totals"]["calls"] == 2
        assert metrics["totals"]["unpriced_calls"] == 1
        assert metrics["totals"]["cost_usd"] > 0, "只有 deepseek 那条计入成本"
