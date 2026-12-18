"""Provider 能力声明。

业务层只问「当前这个后端支持什么」，不问它是谁。加一家厂商 = 在这里加一行
声明，业务代码不动；某个能力不支持时业务层必须**降级**，不能假装支持
（比如非 deepseek 的厂商不该回传 `reasoning_content`，否则严格一点的实现
直接 400）。

**思考只有一种表达方式**：OpenAI 官方的 `reasoning_effort`，业务层只说这次
要不要思考，翻译成具体值由能力层负责。厂商的私有开关字段（DeepSeek 的
`thinking: {"type": ...}`）一律不下发——实测 `reasoning_effort: "none"` 就是
真关思考（等价于 `thinking:disabled`），两条路并存只会多出要维护的分支。

`reasoning_off_value` 就是「关」这个语义在该厂商下的取值：DeepSeek 认
`none`，OpenAI 官方认 `minimal`，还有些网关两个都不认。声明成 `None` 表示
这家没有可靠的关闭值，此时**整个字段省略**，让它落到服务端默认档——传个空
字符串或瞎猜的值，轻则静默按默认跑，重则 400。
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
    # 有没有 DeepSeek 的 `/v1/tools/search`（搜索结果 + 正文一次拿到）。
    # 这是服务端的私有端点，不是 OpenAI 协议的一部分，换一家就没有。
    supports_search: bool = False
    # 响应里的 reasoning_content 是否能在 follow-up 请求里原样带回去
    supports_reasoning_passthrough: bool = False
    # 「关掉思考」在 reasoning_effort 里的取值（DeepSeek 是 "none"）。
    # None = 这家没有可靠的关闭值，此时整个字段都不会下发。
    reasoning_off_value: str | None = None
    # 认不认 OpenAI 官方的 reasoning_effort
    supports_reasoning_effort: bool = True


DEEPSEEK = Capabilities(
    name="deepseek",
    supports_tools=True,
    supports_vision=True,
    supports_balance=True,
    supports_search=True,
    supports_reasoning_passthrough=True,
    # 实测：none 等同 thinking:{"type":"disabled"}，真关思考。
    reasoning_off_value="none",
    supports_reasoning_effort=True,
)

# 通用 OpenAI 兼容档：任何按 OpenAI 协议实现、但不是 DeepSeek 的网关。
# 保守声明——不回传 reasoning_content（严格实现会 400）、不发「关思考」的
# 具体值（各家认的字面量不一样，发错不会报错、只会静默按默认档跑）。
OPENAI_COMPAT = Capabilities(
    name="openai",
    supports_tools=True,
    supports_vision=True,
    supports_balance=False,
    supports_search=False,
    supports_reasoning_passthrough=False,
    reasoning_off_value=None,
    supports_reasoning_effort=True,
)

ANTIGRAVITY = Capabilities(
    name="antigravity",
    supports_tools=True,
    supports_vision=True,
    supports_balance=False,
    supports_reasoning_passthrough=False,
    # SDK 自己管思考档，不走 HTTP payload。
    reasoning_off_value=None,
    supports_reasoning_effort=False,
)

# 默认/未知开关值都按 OpenAI 兼容 HTTP（deepseek）处理，和 ai_server 的回落一致。
KNOWN: dict[str, Capabilities] = {
    "deepseek": DEEPSEEK,
    "antigravity": ANTIGRAVITY,
    "openai": OPENAI_COMPAT,
}


def for_provider(name: str) -> Capabilities:
    return KNOWN.get((name or "").strip().lower(), DEEPSEEK)


def active_provider_name() -> str:
    """当前**实际**在跑的那个 provider 名。

    只有两件事需要判断，其余全部查 `KNOWN` 注册表——加一家厂商只在这里加一行
    声明，不再写 if/elif：

    1. antigravity 是 SDK 路径，SDK 缺失/没 key 时请求回落到 HTTP 那条路；
    2. 没注册的名字一律按 deepseek 处理（和 ai_server 的回落一致）。
    """
    if antigravity_provider.enabled():
        # 开关开着但 SDK/key 缺失 → 请求实际走 HTTP，能力必须按 deepseek 算
        return "antigravity" if antigravity_provider.available() else "deepseek"
    name = str(getattr(Config, "AI_PROVIDER", "") or "deepseek").strip().lower()
    return name if name in KNOWN else "deepseek"


def current() -> Capabilities:
    """当前真正在跑的后端的能力集。

    必须按「实际那条路」算，不能按开关名算：antigravity 没装 SDK 时请求走的是
    OpenAI 兼容 HTTP，能力要是按 antigravity 算，就会漏发 reasoning_effort
    （静默变贵）、不回传 reasoning_content（400）、余额误报不支持。
    """
    return for_provider(active_provider_name())


# ── 工具按能力过滤 ────────────────────────────────────────
# 工具名 → 需要的 Capabilities 字段。没列在这里的工具一律可用。
# 这张表是「模型看不到就调不了」的闸门：光声明能力不筛 schema，模型照样会
# 去调一个调不通的工具，然后把错误当答案讲给用户。`check_balance` 就是现成
# 的例子——切到不支持余额查询的后端后，它查回来的还是 DeepSeek 的余额，而
# 对话已经跑在另一家上了，等于给用户看假数据。
TOOL_CAPABILITY: dict[str, str] = {
    "check_balance": "supports_balance",
    # 搜索是 DeepSeek 私有的 `/v1/tools/search`，走 OpenAI 兼容档的网关没有它。
    # 声明了能力却不摘工具，模型照样会去调，然后拿到一句「搜索没成」。
    "web_search": "supports_search",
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


def reasoning_param(thinking: bool, *, effort: str | None = None,
                    caps: Capabilities | None = None) -> dict[str, Any]:
    """把「这次要不要思考」翻译成请求参数。业务层只说 True/False。

    - 厂商不认 `reasoning_effort`（antigravity 走 SDK）→ 什么都不发
    - 要思考 → 下发档位（默认 `AI_REASONING_EFFORT`）
    - 不思考 → 下发这家的「关」值；没有可靠关闭值就整个省略
    """
    resolved = caps or current()
    if not resolved.supports_reasoning_effort:
        return {}
    if thinking:
        return {"reasoning_effort": effort or Config.AI_REASONING_EFFORT}
    # 空字符串也当「没有」：发个空值比不发更糟，网关会当成非法枚举或直接忽略。
    if not resolved.reasoning_off_value:
        return {}
    return {"reasoning_effort": resolved.reasoning_off_value}


def startup_line() -> str:
    """启动时打一行：**实际在跑的那个**是谁、为什么，日志里能看出有没有静默回落。"""
    if active_provider_name() == "antigravity":
        return f"AI provider: antigravity（model={Config.ANTIGRAVITY_MODEL}）"
    reason = antigravity_provider.unavailable_reason()
    # 默认走 deepseek 是正常状态，别把「没开开关」写成「回落原因」。
    if reason and antigravity_provider.enabled():
        return f"AI provider: deepseek（回落原因：{reason}）"
    return "AI provider: deepseek"
