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
from typing import Any, Callable

import antigravity_provider
from config import Config


@dataclass(frozen=True)
class Capabilities:
    """一家后端声明的能力。字段名是协议语义，不带厂商名。"""

    name: str
    supports_tools: bool = True
    supports_balance: bool = False
    # 响应里的 reasoning_content 是否能在 follow-up 请求里原样带回去
    supports_reasoning_passthrough: bool = False
    # 「关掉思考」在 reasoning_effort 里的取值（DeepSeek 是 "none"）。
    # None = 这家没有可靠的关闭值，此时整个字段都不会下发。
    reasoning_off_value: str | None = None
    # 认不认 OpenAI 官方的 reasoning_effort
    supports_reasoning_effort: bool = True
    # 「关掉思考」要下发的 reasoning_effort 值。没有 `thinking` 开关的后端
    # 只能靠这个表达"别思考"；填 None 表示**整个省略**该字段、退回服务端默认档。
    # DeepSeek 先保持 None：它有自己的 thinking 开关，删方言要等真机验过
    # `reasoning_effort: "none"` 确实被接受（否则是变慢变贵、而且没人报错）。
    reasoning_off_value: str | None = None


DEEPSEEK = Capabilities(
    name="deepseek",
    supports_tools=True,
    supports_balance=True,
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
    supports_balance=False,
    supports_reasoning_passthrough=False,
    reasoning_off_value=None,
    supports_reasoning_effort=True,
)

ANTIGRAVITY = Capabilities(
    name="antigravity",
    supports_tools=True,
    supports_balance=False,
    supports_reasoning_passthrough=False,
    # SDK 自己管思考档，不走 HTTP payload。
    reasoning_off_value=None,
    supports_reasoning_effort=False,
)

# 主对话第一跳用的 Gemini（OpenAI 兼容端点）。它**不是** `AI_PROVIDER` 的取值，
# 所以不进 `KNOWN`：主对话走它，后台调用仍然走 `AI_BASE_URL` 网关，两条链路的
# 能力必须分开问。能力上是典型严格实现——没有 thinking 方言（给了会 400）、
# 没有余额接口、不回传 reasoning_content，只认官方 reasoning_effort。
GEMINI = Capabilities(
    name="gemini",
    supports_tools=True,
    supports_balance=False,
    supports_reasoning_passthrough=False,
    supports_reasoning_effort=True,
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
    caps = for_provider(active_provider_name())
    # 名字还叫 deepseek、但地址已经指向别家网关时，不能沿用 DeepSeek 的能力：
    # 余额接口是它家私有的，`check_balance` 会拿 A 家的 key 去查 B 家的余额，
    # 给用户看假数据；thinking 方言同理。退保守集，宁可少发字段。
    if caps is DEEPSEEK and not _base_url_is_deepseek():
        return OPENAI_COMPAT
    return caps


def _base_url_is_deepseek() -> bool:
    """`AI_BASE_URL` 是否仍然指向 DeepSeek 官方端点。"""
    url = str(getattr(Config, "AI_BASE_URL", "") or "")
    return "api.deepseek.com" in url


# ── 工具可见性 ────────────────────────────────────────────
# 两张表回答两个不同的问题，**不要混**：
#   TOOL_CAPABILITY —— 「换一家后端还能用吗」，查 Capabilities；
#   TOOL_READINESS  —— 「这套配置配好了吗」，查 Config，与 provider 无关。
#
# 混过的后果是可见性跟着**错的对象**走。`web_search` 原来挂在 provider 的
# `supports_search` 上，于是「用户把主对话切到 Gemini + 搜索已经配好」这一行
# 变成隐藏——搜索明明打的是 DeepSeek 的端点，跟对话后端一点关系都没有。
# 能力位建模的是「这家厂商有没有这个端点」，而可换性的要点恰恰是搜索**不跟着
# 对话后端换**，所以它只该问「搜索服务自己配没配」。
TOOL_CAPABILITY: dict[str, str] = {
    "check_balance": "supports_balance",
}

TOOL_READINESS: dict[str, Callable[[], bool]] = {
    "web_search": Config.search_configured,
}


def tool_allowed(tool_name: str, caps: Capabilities | None = None) -> bool:
    """这个工具在当前配置下是否应该下发给模型。"""
    ready = TOOL_READINESS.get(tool_name)
    if ready is not None and not ready():
        return False
    needed = TOOL_CAPABILITY.get(tool_name)
    if not needed:
        return True
    return bool(getattr(caps or current(), needed, False))


def filter_tools(tools: list[dict[str, Any]],
                 caps: Capabilities | None = None) -> list[dict[str, Any]]:
    """去掉当前配置下用不了的工具，保持原有顺序。"""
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
