"""Provider 能力声明。

业务层只问「当前这个后端支持什么」，不问它是谁。加一家厂商 = 在这里加一行
声明，业务代码不动；某个能力不支持时业务层必须**降级**，不能假装支持
（比如非 deepseek 的厂商不该回传 `reasoning_content`，也不该收到厂商私有的
`thinking` 字段，否则严格一点的实现直接 400）。

`supports_thinking_toggle` 指的是 DeepSeek 私有的 `thinking: {"type": ...}`。
它和 `supports_reasoning_effort` 是两件事：后者只是档位（low / high / max），
关不掉思考。vision / judge / profile / summary 这些后台调用本来就该不思考，
靠的就是这个开关；后端没有它时客户端只能不下发思考参数，落到服务端自己的
默认档——所以能力位必须如实声明，不能让业务层猜。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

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

# 主对话第一跳用的 Gemini（OpenAI 兼容端点）。它**不是** `AI_PROVIDER` 的取值，
# 所以不进 `KNOWN`：主对话走它，后台调用仍然走 `AI_BASE_URL` 网关，两条链路的
# 能力必须分开问。能力上是典型严格实现——没有 thinking 方言（给了会 400）、
# 没有余额接口、不回传 reasoning_content，只认官方 reasoning_effort。
GEMINI = Capabilities(
    name="gemini",
    supports_tools=True,
    supports_vision=True,
    supports_balance=False,
    supports_reasoning_passthrough=False,
    supports_thinking_toggle=False,
    supports_reasoning_effort=True,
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

    开关是 antigravity 但 SDK/key 缺失时 `available()` 为 False，请求实际走
    OpenAI 兼容 HTTP（deepseek 那套配置），能力**必须按实际那条路算**。
    按开关名算会出事：DeepSeek 漏传 `thinking` 会默认成 high effort（贵），
    不回传 reasoning_content 在思考开启时会 400。
    """
    # 唯一真源：provider_label() 已经把「开关开没开、SDK/key 在不在」解析成
    # 实际落点；能力层再自己判断一遍，两份判断迟早分叉（Aya ① 就是这么漏的）。
    return for_provider(antigravity_provider.provider_label())


def thinking_extra(caps: Capabilities, *, thinking: bool, effort: str) -> dict[str, Any]:
    """「这一轮要不要思考」的全部表达，按能力位拼，不按厂商名。

    - 有 `thinking` 开关的后端（DeepSeek）：下发 `thinking:{type}`；
    - 只有 `reasoning_effort` 的后端（Gemini）：思考时只发档位。

    **两个字段不能同时发**，所以只有这一份实现：两份实现迟早有一份会两个都
    发出去，而那个 400 只会出现在线上。
    """
    extra: dict[str, Any] = {}
    if caps.supports_thinking_toggle:
        extra["thinking"] = {"type": "enabled" if thinking else "disabled"}
    if thinking and caps.supports_reasoning_effort:
        extra["reasoning_effort"] = effort
    return extra


# ── 工具按能力过滤 ────────────────────────────────────────
# 工具名 → 需要的 Capabilities 字段。没列在这里的工具一律可用。
# 这张表是「模型看不到就调不了」的闸门：光声明能力不筛 schema，模型照样会
# 去调一个调不通的工具，然后把错误当答案讲给用户。`check_balance` 就是现成
# 的例子——切到不支持余额查询的后端后，它查回来的还是 DeepSeek 的余额，而
# 对话已经跑在另一家上了，等于给用户看假数据。
TOOL_CAPABILITY: dict[str, str] = {
    "check_balance": "supports_balance",
}


def tool_allowed(tool_name: str, caps: Capabilities | None = None) -> bool:
    """这个工具在当前 provider 下是否应该下发给模型。"""
    needed = TOOL_CAPABILITY.get(tool_name)
    if not needed:
        return True
    return bool(getattr(caps or current(), needed, False))


def filter_tools(tools: list[dict[str, Any]],
                 caps: Capabilities | None = None) -> list[dict[str, Any]]:
    """去掉当前 provider 做不到的工具，保持原有顺序。"""
    resolved = caps or current()
    return [
        t for t in tools
        if tool_allowed((t.get("function") or {}).get("name", ""), resolved)
    ]


def startup_line() -> str:
    """启动时打一行：**实际在跑的那个**是谁、为什么，日志里能看出有没有静默回落。"""
    if antigravity_provider.provider_label() == "antigravity":
        return f"AI provider: antigravity（model={Config.ANTIGRAVITY_MODEL}）"
    reason = antigravity_provider.unavailable_reason()
    # 默认走 deepseek 是正常状态，别把「没开开关」写成「回落原因」。
    if reason and antigravity_provider.enabled():
        return f"AI provider: deepseek（回落原因：{reason}）"
    return "AI provider: deepseek"
