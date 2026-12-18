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

# 主对话的第一跳：Gemini 的 OpenAI 兼容端点。它**不是** AI_PROVIDER 的又一种
# 落点，而是另一条链路——主对话走它，判官 / 画像 / 记忆 / 摘要 / 工具后续措辞
# 仍然打 AI_BASE_URL 那个国内网关。所以它不进 KNOWN：`current()` 回答的是
# 「后台那条路能做什么」，而主对话的能力要单独问（见下面的 GEMINI 声明）。
GEMINI = Capabilities(
    name="gemini",
    supports_tools=True,
    # 视觉仍走网关（这一版不碰 vision_analyze），这里声明不支持，免得以后有人
    # 以为主对话这条链路能接图。
    supports_vision=False,
    supports_balance=False,
    supports_reasoning_passthrough=False,
    # Gemini 不认 DeepSeek 的 `thinking` 方言；而且 thinking 与 reasoning_effort
    # 不能同时发。只发官方 reasoning_effort。
    supports_thinking_toggle=False,
    supports_reasoning_effort=True,
)

# 默认/未知开关值都按 OpenAI 兼容 HTTP（deepseek）处理，和 ai_server 的回落一致。
KNOWN: dict[str, Capabilities] = {
    "deepseek": DEEPSEEK,
    "antigravity": ANTIGRAVITY,
}


def gemini_active() -> bool:
    """主对话这一轮会不会真的打 Gemini：开关 + key 都要有。

    没有 key 时整条第一跳关掉，行为与接入前完全一致——回滚开关就是
    `AI_PROVIDER=deepseek` 或者清空 `GEMINI_API_KEY`。
    """
    provider = str(getattr(Config, "AI_PROVIDER", "") or "").strip().lower()
    return provider == "gemini" and bool(
        str(getattr(Config, "GEMINI_API_KEY", "") or "").strip()
    )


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
    if gemini_active():
        return (
            f"AI provider: gemini（主对话 model={Config.GEMINI_MODEL}；"
            f"后台 model={Config.AI_MODEL}）"
        )
    if antigravity_provider.provider_label() == "antigravity":
        return f"AI provider: antigravity（model={Config.ANTIGRAVITY_MODEL}）"
    reason = antigravity_provider.unavailable_reason()
    # 默认走 deepseek 是正常状态，别把「没开开关」写成「回落原因」。
    if reason and antigravity_provider.enabled():
        return f"AI provider: deepseek（回落原因：{reason}）"
    return "AI provider: deepseek"
