"""主对话的第一跳：Google Gemini 的 OpenAI 兼容端点。

它是**另一条链路**，不是 `AI_BASE_URL` 的另一个取值：主对话每轮先问这里一次，
判官 / 画像 / 记忆 / 摘要 / 视觉照旧打 `AI_BASE_URL` 那个网关。

三条硬约束，全部来自线上实测：

1. **每轮恰好一次**。免费档硬限 5 次/分钟（`generate_content_free_tier_requests`
   `limit: 5`），多一次就是群聊卡死。所以这里不用带 `Retry` 的 session——一个
   429 被自动重试三次，等于把本来就不够的额度当场打光。
2. **失败不重试、不换参数**，只把错误类型交回去。要不要回落、回落到哪，是
   `ai_server` 的决定；这一层不许自作主张重发。
3. **只有这条链路带 `proxies=`**（见 `ai_proxy`）。网关、QQ、网易云、用户发来的
   图片 URL 一律直连。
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

# 错误类型是给日志和 metrics 看的最小分类，不做文案——文案在 ai_server/用户侧。
ERR_TIMEOUT = "timeout"
ERR_CONNECTION = "connection"
ERR_HTTP = "http"
ERR_BAD_JSON = "non_json"
ERR_SHAPE = "unexpected_shape"
# 200 但没有 content、也没有 tool_calls：思考把 token 预算吃完的典型表现
# （Gemini 的 thinking 和 max_tokens 互相挤占）。当成功返回的话，用户会收到
# 一条空消息——这比报错更难查。
ERR_EMPTY = "empty_content"


def available() -> bool:
    """配置上是否接上了这条链路。`GEMINI_API_KEY` 为空即整条关闭。"""
    return bool(getattr(Config, "GEMINI_API_KEY", "")) and bool(
        getattr(Config, "GEMINI_BASE_URL", "")
    )


def chat_url() -> str:
    """`GEMINI_BASE_URL` 是 base（`.../v1beta/openai`），补上路径。"""
    base = (Config.GEMINI_BASE_URL or "").strip().rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return base + "/chat/completions"


def build_payload(server: Any) -> dict[str, Any]:
    """请求体。刻意只发 OpenAI 兼容端点一定认的字段。

    `response_format` / `frequency_penalty` 这些 DeepSeek 吃得下的字段这里不发：
    兼容层对未支持的字段是 400 还是忽略，各家不一样，而这条链路每轮只有一次机会。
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
    # 思考只发官方 `reasoning_effort`：Gemini 不认 DeepSeek 的 `thinking` 方言，
    # 而且这两个字段不能同时用。拼装逻辑和能力层共用一份。
    payload.update(ai_capabilities.reasoning_param(
        thinking=server.thinking_type == "enabled",
        effort=Config.GEMINI_EFFORT,
        caps=caps,
    ))
    return payload


def request(server: Any) -> tuple[dict[str, Any], str]:
    """发一次，返回 `(assistant message, 错误类型)`；错误类型为空串表示成功。

    调用方（`ai_server`）在拿到非空错误类型时回落网关重发一次，这里绝不重试。
    `server.gemini_calls` 是「这一轮打了几次 Gemini」的计数器：只在 0 时允许发，
    发一次就 +1——这条不变量写在代码里，不靠测试兜着。
    """
    if getattr(server, "gemini_calls", 0):
        return {}, "already_called"

    url = chat_url()
    payload = build_payload(server)
    started = time.perf_counter()
    server.gemini_calls = 1

    def _record(usage: dict | None, error: str) -> None:
        ai_metrics.record(
            source=getattr(server, "source", "chat"), kind="chat",
            model=Config.GEMINI_MODEL, provider="gemini",
            group_id=getattr(server, "group_id", ""),
            latency_ms=(time.perf_counter() - started) * 1000,
            usage=usage, success=not error, error=error,
        )

    try:
        response = requests.post(
            url,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": f"Bearer {Config.GEMINI_API_KEY}",
            },
            json=payload,
            # 只有 Google 走代理；其余 host 这里拿到的是 None（requests 默认直连）。
            proxies=ai_proxy.for_url(url),
            timeout=Config.REQUEST_TIMEOUT,
        )
    except requests.Timeout:
        logger.warning("Gemini 第一跳超时（%ss）", Config.REQUEST_TIMEOUT)
        _record(None, ERR_TIMEOUT)
        return {}, ERR_TIMEOUT
    except requests.RequestException as exc:
        logger.warning("Gemini 第一跳连接失败：%s", type(exc).__name__)
        _record(None, f"{ERR_CONNECTION}:{type(exc).__name__}")
        return {}, f"{ERR_CONNECTION}:{type(exc).__name__}"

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

    # tool_calls 带空 content 是**合法**的（函数调用就长这样），不算空回复。
    if not (message.get("content") or "").strip() and not message.get("tool_calls"):
        logger.warning("Gemini 第一跳返回空 content（thinking 吃掉了 token 预算？）")
        _record(data, ERR_EMPTY)
        return {}, ERR_EMPTY

    _record(data, "")
    return message, ""
