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
    # 「关掉思考」要下发的 reasoning_effort 值。没有 `thinking` 开关的后端
    # 只能靠这个表达"别思考"；填 None 表示**整个省略**该字段、退回服务端默认档。
    # DeepSeek 先保持 None：它有自己的 thinking 开关，删方言要等真机验过
    # `reasoning_effort: "none"` 确实被接受（否则是变慢变贵、而且没人报错）。
    reasoning_off_value: str | None = None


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

# 通用 OpenAI 兼容网关：认官方 reasoning_effort，但没有 DeepSeek 的 thinking
# 方言、没有余额接口、也不回传 reasoning_content（严格实现会因未知字段 400）。
OPENAI = Capabilities(
    name="openai",
    supports_tools=True,
    supports_vision=True,
    supports_balance=False,
    supports_reasoning_passthrough=False,
    supports_thinking_toggle=False,
    supports_reasoning_effort=True,
    reasoning_off_value=None,
)

# Google 的 OpenAI 兼容端点。主对话走它（每轮 1 次），所以这里声明的是
# 「主对话能做/不能做什么」：没有余额接口、不回传 reasoning_content、不发
# DeepSeek 的 thinking 方言（Gemini 认官方 reasoning_effort）；视觉固定走
# AI_BASE_URL 网关，所以这里声明不支持图，免得主对话接了一份没人用的图。
GEMINI = Capabilities(
    name="gemini",
    supports_tools=True,
    supports_vision=False,
    supports_balance=False,
    supports_reasoning_passthrough=False,
    supports_thinking_toggle=False,
    supports_reasoning_effort=True,
    reasoning_off_value=None,
)

# AI_BASE_URL 指向国内网关（跑 deepseek 模型）时的能力。它和 DeepSeek 官方
# 同一个方言，所以 thinking 开关可用；但没有余额接口，也不该把网关之外的
# reasoning_content 当自家字段回传。
GATEWAY = Capabilities(
    name="gateway",
    supports_tools=True,
    supports_vision=True,
    supports_balance=False,
    supports_reasoning_passthrough=False,
    supports_thinking_toggle=True,
    supports_reasoning_effort=True,
    reasoning_off_value=None,
)

# 默认/未知开关值都按 OpenAI 兼容 HTTP（deepseek）处理，和 ai_server 的回落一致。
KNOWN: dict[str, Capabilities] = {
    "deepseek": DEEPSEEK,
    "antigravity": ANTIGRAVITY,
    "openai": OPENAI,
    "gemini": GEMINI,
    "gateway": GATEWAY,
}


def for_provider(name: str) -> Capabilities:
    return KNOWN.get((name or "").strip().lower(), DEEPSEEK)


def current() -> Capabilities:
    """当前主对话真正在跑的后端。

    开关是 antigravity 但 SDK/key 缺失时 `available()` 为 False，请求实际走
    OpenAI 兼容 HTTP（deepseek 那套配置），能力**必须按实际那条路算**。
    按开关名算会出事：DeepSeek 漏传 `thinking` 会默认成 high effort（贵），
    不回传 reasoning_content 在思考开启时会 400。
    """
    # 主对话切到 Gemini 时，落点就是 Gemini——但它只在 key 存在时才算数，
    # 没 key 会整体回落网关（见 ai_server），能力也得跟着回落那套算。
    if gemini_active():
        return GEMINI
    # 唯一真源：provider_label() 已经把「开关开没开、SDK/key 在不在」解析成
    # 实际落点；能力层再自己判断一遍，两份判断迟早分叉（Aya ① 就是这么漏的）。
    label = antigravity_provider.provider_label()
    caps = for_provider(label)
    # 名字还叫 deepseek、但地址已经指向别家网关时，不能沿用 DeepSeek 的能力：
    # `thinking` 方言和余额接口都是它家私有的。按「实际落在哪」退保守集。
    if caps is DEEPSEEK and not _base_url_is_deepseek():
        return OPENAI
    return caps


def gemini_active() -> bool:
    """这一轮主对话会不会真的打 Gemini（开关 + key 都要有）。"""
    provider = str(getattr(Config, "AI_PROVIDER", "") or "").strip().lower()
    key = str(getattr(Config, "GEMINI_API_KEY", "") or "").strip()
    return provider == "gemini" and bool(key)


def gateway() -> Capabilities:
    """`AI_BASE_URL` 这个落点的能力。

    主对话可能已经切到 Gemini，判官 / 画像 / 记忆 / 摘要 / 视觉仍然打网关，
    Gemini 失败也是回落它。两条路的能力必须分开问：拿主对话的能力去拼后台
    请求（或反过来），就是把 A 家的方言发给 B 家。
    """
    provider = str(getattr(Config, "AI_PROVIDER", "") or "").strip().lower()
    if provider == "openai":
        return OPENAI
    if _base_url_is_deepseek():
        return DEEPSEEK
    return GATEWAY


def _base_url_is_deepseek() -> bool:
    """`AI_BASE_URL` 是否仍然指向 DeepSeek 官方端点。"""
    url = str(getattr(Config, "AI_BASE_URL", "") or "")
    return "api.deepseek.com" in url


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
