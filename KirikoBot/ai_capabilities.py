"""Provider 能力声明。

业务层只问「当前这个后端支持什么」，不问它是谁。加一家厂商 = 在这里加一行
声明，业务代码不动；某个能力不支持时业务层必须**降级**，不能假装支持
（比如非 deepseek 的厂商不该回传 `reasoning_content`，也不该收到厂商私有的
`thinking` 字段，否则严格一点的实现直接 400）。

`supports_thinking_toggle` 指的是 DeepSeek 私有的 `thinking: {"type": ...}`。
不能简单删掉：quick_chat 的注释里记着，漏传这个字段时服务端会默认成
`high` effort，vision / judge 这些本该关思考的调用会静默变贵。
"""
from __future__ import annotations

from dataclasses import dataclass

import antigravity_provider
from config import Config


@dataclass(frozen=True)
class Capabilities:
    """一家后端声明的能力。字段名是协议语义，不带厂商名。"""

    name: str
    supports_tools: bool = True
    supports_vision: bool = True
    supports_balance: bool = False
    # 响应里的 reasoning_content 是否能在 follow-up 请求里原样带回去
    supports_reasoning_passthrough: bool = False
    # 有没有「关掉思考」的开关（DeepSeek 的 thinking:{type:disabled}）。
    # 没有的话「不思考」只能靠不下发参数来表达。
    supports_thinking_toggle: bool = False
    # 认不认 OpenAI 官方的 reasoning_effort（只有档位，没有 OFF）
    supports_reasoning_effort: bool = True


DEEPSEEK = Capabilities(
    name="deepseek",
    supports_tools=True,
    supports_vision=True,
    supports_balance=True,
    supports_reasoning_passthrough=True,
    supports_thinking_toggle=True,
    supports_reasoning_effort=True,
)

ANTIGRAVITY = Capabilities(
    name="antigravity",
    supports_tools=True,
    supports_vision=True,
    supports_balance=False,
    supports_reasoning_passthrough=False,
    supports_thinking_toggle=False,
    supports_reasoning_effort=False,
)

# 默认/未知开关值都按 OpenAI 兼容 HTTP（deepseek）处理，和 ai_server 的回落一致。
KNOWN: dict[str, Capabilities] = {
    "deepseek": DEEPSEEK,
    "antigravity": ANTIGRAVITY,
}


def for_provider(name: str) -> Capabilities:
    return KNOWN.get((name or "").strip().lower(), DEEPSEEK)


def current() -> Capabilities:
    """当前真正在跑的后端。

    开关是 antigravity 但 SDK/key 缺失时 `available()` 为 False、请求实际发往
    deepseek，能力也必须跟着算 deepseek，否则业务层会按 antigravity 的声明
    去降级（白丢 reasoning_content / 余额按钮）。
    """
    if antigravity_provider.available():
        return ANTIGRAVITY
    return for_provider(Config.AI_PROVIDER)


def startup_line() -> str:
    """启动时打一行：谁在跑、为什么，日志里能直接看出有没有静默回落。"""
    return f"AI provider: {current().name}（{antigravity_provider.active_reason()}）"
