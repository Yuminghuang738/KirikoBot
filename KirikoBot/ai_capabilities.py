"""AI 调用的能力声明层。

业务层只问能力，不问厂商：`ai_capabilities.current().supports_vision`。加一个
新供应商时只在这里加一份 `Capabilities`，业务代码一行都不用改。

目前的实现只有一个：纯 HTTP 的 OpenAI 兼容协议（`AI_BASE_URL` /
`AI_API_KEY` / `AI_MODEL`）。换通义 / 月之暗面 / 智谱 / SiliconFlow 都是改
`.env`，所以这里只有一份能力表。

Google Antigravity 的 SDK provider 已停用（阿里云成都出不了 Google、登录态在
D-Bus keyring 里），能不能上生产待定。真接回来时在下面加一份
`Capabilities(name="antigravity", ...)` 并让 `current()` 按开关挑，就走同一套
业务路径。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Capabilities:
    """一个 AI 供应商能做什么。字段名就是业务层问的问题。"""

    name: str
    # 支持 function calling（tools / tool_choice）
    supports_tools: bool
    # 支持图片输入（vision）
    supports_vision: bool
    # 支持把 assistant 的 reasoning_content 原样回传给下一轮。严格厂商收到不
    # 认识的字段会 400，所以只有声明支持的才回传。
    supports_reasoning_passthrough: bool
    # 支持带 reasoning_effort 控制思考档位
    supports_reasoning_effort: bool
    # 有余额查询接口（/api/balance 走同一家 API key）
    supports_balance: bool


# 纯 HTTP、OpenAI 兼容协议。DeepSeek 与本项目默认走这一条。
OPENAI_HTTP = Capabilities(
    name="openai-http",
    supports_tools=True,
    supports_vision=True,
    supports_reasoning_passthrough=True,
    supports_reasoning_effort=True,
    supports_balance=True,
)

# 什么都不能做：调用前先问这个，业务就能统一降级。
UNAVAILABLE = Capabilities(
    name="unavailable",
    supports_tools=False,
    supports_vision=False,
    supports_reasoning_passthrough=False,
    supports_reasoning_effort=False,
    supports_balance=False,
)


def current() -> Capabilities:
    """当前生效的供应商能力。换了供应商只改这一个函数的挑选逻辑。"""
    return OPENAI_HTTP


def supports_tools() -> bool:
    return current().supports_tools


def supports_vision() -> bool:
    return current().supports_vision


def supports_reasoning_passthrough() -> bool:
    return current().supports_reasoning_passthrough


def supports_reasoning_effort() -> bool:
    return current().supports_reasoning_effort


def supports_balance() -> bool:
    return current().supports_balance
