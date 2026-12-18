"""主对话的第一跳：Google Gemini 的 OpenAI 兼容端点。

它是**另一条链路**，不是 `AI_BASE_URL` 的另一个取值：主对话每轮先问这里，
判官 / 画像 / 记忆 / 摘要 / 工具后续措辞仍然打 `AI_BASE_URL` 那个国内网关。

两条硬约束，都来自线上实测：

1. **每轮恰好一次**。免费档硬限 5 次/分钟（`generate_content_free_tier_requests`
   `limit: 5`），多一轮就是群聊直接卡死。所以这里不带 Retry：一个 429 被自动
   重试三次，等于把本来就不够的额度当场打光。
2. **失败不重试、不换参数**，只把错误类型交回去。回落是 `ai_server` 的决定，
   这一层不许自作主张重发。

工具调用和回复文本在同一条响应里拿（`content` 和 `tool_calls` 可以共存），
所以「工具跑完再问一次模型补措辞」这件事这里**不存在**——那是 agent 循环，
一循环就每轮 2 次以上调用。
"""
from __future__ import annotations

import logging
import time
from typing import Any

import requests

import ai_capabilities
import ai_metrics
import ai_proxy
from config import Config

logger = logging.getLogger(__name__)

# 错误类型：给日志和 metrics 的最小分类，不做文案——文案在 ai_server/用户侧。
ERR_TIMEOUT = "timeout"
ERR_CONNECTION = "connection"
ERR_HTTP = "http"
ERR_BAD_JSON = "non_json"
ERR_SHAPE = "unexpected_shape"
# 200 但没有 content、也没有 tool_calls：思考把 token 预算吃完了的典型表现
# （Gemini 的 thinking 和 max_tokens 互相挤占）。当成功收下的话，用户会收到
# 一条空消息——那比报错更难查。
ERR_EMPTY = "empty_content"


def endpoint() -> str:
    """完整端点。配置里存的是**基础地址**（…/v1beta/openai），路径由代码补——
    换分区端点时只改 base，不用记完整路径。"""
    base = str(Config.GEMINI_BASE_URL or "").strip().rstrip("/")
    # 两种写法都收：base（…/v1beta/openai）或完整地址。线上 .env 给的是前者，
    # 但历史配置里有直接贴完整路径的，拼两次会 404。
    if base.endswith("/chat/completions"):
        return base
    return f"{base}/chat/completions"


def build_payload(server: Any) -> dict[str, Any]:
    """请求体。只发 OpenAI 兼容端点一定认的字段。

    `response_format` / `frequency_penalty` / `presence_penalty` 这些 DeepSeek
    吃得下的字段这里不发：兼容层对未支持字段是 400 还是忽略，各家不一样，而
    这条链路每轮只有一次机会。
    """
    caps = ai_capabilities.GEMINI
    payload: dict[str, Any] = {
        "model": Config.GEMINI_MODEL,
        "messages": [
            {"role": "system", "content": server.system_text},
            *server.history_list,
            {"role": "user", "content": server.user_text},
        ],
        "max_tokens": 6000,
        "temperature": 0,
        "stream": False,
    }
    if caps.supports_tools and server.tools:
        payload["tools"] = server.tools
        payload["tool_choice"] = "auto"
    # 思考只发官方 reasoning_effort。Gemini 不认 DeepSeek 的 `thinking` 方言，
    # 这两个字段也不能同时发——能力位里 supports_thinking_toggle=False 说的就是
    # 这件事，别在这里手写 if。
    if server.thinking_type == "enabled" and caps.supports_reasoning_effort:
        payload["reasoning_effort"] = Config.GEMINI_EFFORT
    return payload


def request(server: Any) -> tuple[dict[str, Any], str]:
    """发一次，返回 `(assistant message, 错误类型)`；错误类型为空串表示成功。

    非空时调用方（`ai_server`）回落网关重发一次，这里绝不重试。
    """
    url = endpoint()
    payload = build_payload(server)
    started = time.perf_counter()

    def _record(usage: dict | None, error: str) -> None:
        ai_metrics.record(
            source=getattr(server, "source", "chat"), kind="chat",
            model=Config.GEMINI_MODEL, provider="gemini",
            group_id=getattr(server, "group_id", ""),
            latency_ms=(time.perf_counter() - started) * 1000,
            usage=usage, success=not error, error=error,
        )

    try:
        response = ai_proxy.post(
            url,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": f"Bearer {Config.GEMINI_API_KEY}",
            },
            json=payload,
            timeout=Config.REQUEST_TIMEOUT,
        )
    except requests.Timeout:
        logger.warning("Gemini 第一跳超时（%ss）", Config.REQUEST_TIMEOUT)
        _record(None, ERR_TIMEOUT)
        return {}, ERR_TIMEOUT
    except requests.RequestException as exc:
        error = f"{ERR_CONNECTION}:{type(exc).__name__}"
        logger.warning("Gemini 第一跳连接失败：%s", type(exc).__name__)
        _record(None, error)
        return {}, error

    if response.status_code != 200:
        error = f"{ERR_HTTP}_{response.status_code}"
        logger.warning("Gemini 第一跳 HTTP %s", response.status_code)
        _record(None, error)
        return {}, error

    try:
        data = response.json()
    except ValueError:
        logger.warning("Gemini 第一跳返回非 JSON")
        _record(None, ERR_BAD_JSON)
        return {}, ERR_BAD_JSON

    try:
        message = data["choices"][0]["message"]
    except (KeyError, IndexError, TypeError):
        logger.warning("Gemini 第一跳返回结构不对：%s", str(data)[:300])
        _record(None, ERR_SHAPE)
        return {}, ERR_SHAPE

    # tool_calls 配空 content 是**合法**的（函数调用就长这样），不算空回复。
    if not (message.get("content") or "").strip() and not message.get("tool_calls"):
        logger.warning("Gemini 第一跳返回空 content（thinking 吃掉了 token 预算？）")
        _record(data, ERR_EMPTY)
        return {}, ERR_EMPTY

    _record(data, "")
    return message, ""
