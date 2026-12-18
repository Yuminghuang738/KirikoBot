"""Provider capability declarations.

业务层只问「这家 provider 能做什么」，不问「这是哪一家」。

## 为什么单独一层

改造前，厂商判定散在业务代码里：`ai_server` 里到处是 `DEEPSEEK_*` 常量，
`main` / `balance_service` / `ai_tools` 里散着 `if antigravity_provider.available()`。
每接一家 provider 都要在业务代码里加一个 `if`，而下面这些其实是**能力**问题，
不是厂商问题——同一个厂商的不同模型、同一个模型的不同接入方式都可能不一样：

- 「关掉思考」是发 `thinking: {type: disabled}`（DeepSeek HTTP）还是干脆不发
  这个参数（纯 OpenAI 兼容网关只认 `reasoning_effort`，没有关闭档）；
- `reasoning_content` 要不要原样回传给 API（DeepSeek 开着思考时必须回传，
  否则 400；严格厂商会因为多了未知字段 400）；
- 能不能查余额、能不能看图、能不能走原生工具调用。

这里只放**声明**，不放实现。业务层读 `active()` 按能力决定行为，provider 本人
不认识任何一个消费者。

## 加新 provider

在 `_PROVIDERS` 里加一条声明即可；没声明的能力一律按 `False` 处理——**默认关**
比**默认开**安全：多给一个能力只会让业务做不该做的事，少给最多是降级。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from config import Config


@dataclass(frozen=True)
class Capabilities:
    """What one provider/endpoint can actually do.

    Every字段默认 False：没声明的能力就是没有，业务层据此降级。
    """

    # 用于日志和 ai_calls.provider 记账，不参与任何判断。
    name: str = "unknown"

    # 原生 function calling。False 时不下发 tools，业务退化成纯文本对话。
    supports_tools: bool = False

    # 图像理解（vision_analyze）。
    supports_vision: bool = False

    # 账户余额查询。/api/balance 与 check_balance 工具都看它。
    supports_balance: bool = False

    # 是否必须把上一轮的 `reasoning_content` 原样塞回 assistant 消息。
    # DeepSeek 开着思考时必须要，否则 400；不要的厂商多了这个字段也会 400。
    supports_reasoning_passthrough: bool = False

    # 有没有「关掉思考」的开关（DeepSeek 的 thinking:{type}）。
    # 没有的话只能不下发 reasoning_effort，让网关用它自己的默认值。
    supports_thinking_toggle: bool = False

    # 认 OpenAI 官方那套 `reasoning_effort`（low / high / max）。
    # 注意：它**没有 OFF 档**，所以 supports_thinking_toggle=False 且这里为
    # True 时，"关思考"只能靠不下发这个参数表达。
    supports_reasoning_effort: bool = False


# ── 注册表 ────────────────────────────────────────────────
# 名字 = Config.AI_PROVIDER 的取值。

_PROVIDERS: dict[str, Capabilities] = {
    # DeepSeek 官方 HTTP（OpenAI 兼容）。四件事都支持，thinking 开关是
    # DeepSeek 自己的扩展字段，strict 厂商不认，所以只在这里开。
    "deepseek": Capabilities(
        name="deepseek",
        supports_tools=True,
        supports_vision=True,
        supports_balance=True,
        supports_reasoning_passthrough=True,
        supports_thinking_toggle=True,
        supports_reasoning_effort=True,
    ),
    # Google Antigravity SDK：进程内 agent，思考档走 SDK 的 ThinkingLevel，
    # 不发 HTTP 请求，所以 reasoning_effort / thinking 字段都与它无关；
    # 也没有余额接口。SDK 自己处理工具循环，reasoning_content 不回传。
    "antigravity": Capabilities(
        name="antigravity",
        supports_tools=True,
        supports_vision=True,
        supports_balance=False,
        supports_reasoning_passthrough=False,
        supports_thinking_toggle=False,
        supports_reasoning_effort=False,
    ),
}

# 未知 / 自定义 provider 的保守档：只假设它能对话，别的都不给。
_GENERIC = Capabilities(name="generic", supports_tools=True, supports_vision=True)


def for_provider(provider: str | None) -> Capabilities:
    """按 provider 名取能力声明；没注册的走保守档。"""
    key = str(provider or "").strip().lower()
    return _PROVIDERS.get(key, _GENERIC)


def active() -> Capabilities:
    """当前生效 provider 的能力。每次现读 Config，便于测试 monkeypatch。"""
    return for_provider(getattr(Config, "AI_PROVIDER", "deepseek"))


# ── 工具按能力过滤 ────────────────────────────────────────
# 工具名 → 需要的 Capabilities 字段。没列在这里的工具一律可用。
# 这张表是「模型看不到就调不了」的闸门：光声明能力不筛 schema，模型照样会
# 去调一个调不通的工具，然后把错误当答案讲给用户。
TOOL_CAPABILITY: dict[str, str] = {
    "check_balance": "supports_balance",
}


def tool_allowed(tool_name: str, caps: Capabilities | None = None) -> bool:
    """这个工具在当前 provider 下是否应该下发给模型。"""
    needed = TOOL_CAPABILITY.get(tool_name)
    if not needed:
        return True
    return bool(getattr(caps or active(), needed, False))


def filter_tools(tools: list[dict[str, Any]],
                 caps: Capabilities | None = None) -> list[dict[str, Any]]:
    """去掉当前 provider 做不到的工具，保持原有顺序。"""
    resolved = caps or active()
    return [
        t for t in tools
        if tool_allowed((t.get("function") or {}).get("name", ""), resolved)
    ]
