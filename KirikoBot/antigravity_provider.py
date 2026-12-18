"""Google Antigravity SDK provider.

`AI_PROVIDER=antigravity` 时，`ai_server` 的 quick_chat / 主对话 / Vision 都走
这里；默认仍是 deepseek，一根开关就能回滚。

## 为什么单独一层

SDK 是**进程内** agent：每次 `async with Agent(cfg)` 都会起一个内置
`localharness` 子进程（实测 RSS 150MB+）。服务器 available 只有 ~700MB，所以：

- 全程串行：模块级锁保证同一时刻只有一个 harness；
- 正常路径一律 `async with`，退出即 kill+reap；
- 等不到锁 / 超时 / harness 疑似卡死都**降级**（返回 None 或错误文案），
  让业务按现有逻辑走默认值，绝不让线程无限堆积。

## 认证

SDK 只认 AI Studio 的 Gemini API key（`api_key` / `GEMINI_API_KEY` / Vertex
ADC），**不读** Antigravity IDE 的登录态。没有 key 时整条路径不可用，直接
降级回 deepseek，不抛给业务层。

## 工具

我们的 20 个工具沿用 `ai_tools_list.py` 的 JSON schema，通过
`ToolWithSchema` 原样下发（裸 callable 会由 inspect 重新生成 schema，枚举和
required 都会丢）。工具执行仍回调 `main.py` 现有的 `handler(robot, ai)`。

SDK 自带的文件/shell/subagent 工具必须关死：`CapabilitiesConfig(enabled_tools=[])`
让它们根本不进模型上下文，再用 `policies=[deny_all(), allow(我们的工具)]`
做第二道闸。`policy.deny()` 单独用是关不掉的（工具仍可见），清空 policies
又会触发 `Agent.__aenter__` 的自检而直接启动失败。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import tempfile
import threading
import time
from typing import Any, Callable

from config import Config

logger = logging.getLogger(__name__)

# 一个 harness 进程 ~150MB，服务器 available ~700MB：进程级串行，不并发。
_AGENT_LOCK = threading.Lock()
# 超时后线程还活着，说明 harness 可能卡死；置位后直接降级，等重启恢复。
_WEDGED = False

# quick_chat 的小时计数（进程内）。judge/profile/memory 频率高，防止后台
# 任务把额度一次烧光。
_QUICK_LOCK = threading.Lock()
_QUICK_CALLS: list[float] = []

# 工具回调会改 ai_server 的状态（ai_message / tool_result_text），而 SDK 可能
# 并发调多个工具；串行执行，避免互相覆盖出错的 arguments。
_TOOL_LOCK = threading.Lock()

_UNAVAILABLE = "antigravity 不可用"

# 只在临时目录里给它一个 workspace；容器里 cwd 是 /app，绝不能让它看到仓库。
_WORKSPACE_DIR = os.path.join(tempfile.gettempdir(), "kiriko_ag_ws")
# 轨迹落盘目录：SDK 不清理，我们只保留最近若干个。
_SAVE_DIR = os.path.join(tempfile.gettempdir(), "kiriko_ag_sessions")
# SDK 默认把应用数据写到 $HOME/.gemini/antigravity；容器换用户或 HOME 只读时
# 会变成每条消息都「服务不可用」。固定在临时目录，和 HOME 无关。
_APP_DATA_DIR = os.path.join(tempfile.gettempdir(), "kiriko_ag_app")
_KEEP_SESSIONS = 30


def enabled() -> bool:
    """配置上是否选了 antigravity。"""
    return str(getattr(Config, "AI_PROVIDER", "deepseek")).lower() == "antigravity"


# 静默回落是 11-24 那次故障的复现路径：开关开着、实际没在用它，机器表面
# 一切正常，只是不说话。每个原因只告警一次（状态恢复时清空，重新计数）。
_WARNED: set[str] = set()


def _warn_once(reason: str, message: str) -> None:
    if reason in _WARNED:
        return
    _WARNED.add(reason)
    logger.warning(message)


def unavailable_reason() -> str:
    """为什么没在跑 antigravity；可用时返回空串。"""
    if not enabled():
        return "AI_PROVIDER 未开启 antigravity"
    if _WEDGED:
        return "harness 已被判定卡死并停用，重启服务可恢复"
    if not getattr(Config, "GEMINI_API_KEY", ""):
        return "GEMINI_API_KEY 为空"
    if _load_sdk() is None:
        return "未安装 google-antigravity（可选依赖，pip install 后重启即可）"
    return ""


def active_reason() -> str:
    """启动日志用：一行说清当前是谁在跑、为什么。"""
    reason = unavailable_reason()
    if not reason:
        return f"AI_PROVIDER=antigravity，model={Config.ANTIGRAVITY_MODEL}"
    return f"回落到 deepseek：{reason}"


def available() -> bool:
    """真正可用：开关打开、SDK 能导入、有 key、harness 没被判定卡死。"""
    reason = unavailable_reason()
    if reason:
        if enabled():
            # 只有「开关开着却没用上」才值得告警；默认走 deepseek 是正常状态。
            _warn_once(reason, f"antigravity 未启用，已回落到 deepseek：{reason}")
        return False
    if _WARNED:
        # 之前告警过的状态恢复了：打一行恢复日志，然后重新计数。
        _WARNED.clear()
        logger.warning("antigravity 恢复可用，切回 AI_PROVIDER=antigravity 路径")
    return True


_SDK_CACHE: dict[str, Any] | None = None
_SDK_LOADED = False
_SDK_LAST_TRY = 0.0


def _import_sdk() -> dict[str, Any] | None:
    """真正导入 SDK；没装/依赖缺失返回 None。拆出来是为了让测试能替换。"""
    try:
        from google.antigravity import Agent, LocalAgentConfig
        from google.antigravity.tools.tool_runner import ToolWithSchema
        from google.antigravity.types import (
            BudgetConfig,
            CapabilitiesConfig,
            GeminiAPIEndpoint,
            GeminiModelOptions,
            Image,
            ModelTarget,
            ModelType,
            ThinkingLevel,
        )
        from google.antigravity.hooks import policy
    except Exception:  # ImportError / 依赖缺失
        logger.debug("antigravity SDK 不可用", exc_info=True)
        return None
    return {
        "Agent": Agent,
        "LocalAgentConfig": LocalAgentConfig,
        "ToolWithSchema": ToolWithSchema,
        "BudgetConfig": BudgetConfig,
        "CapabilitiesConfig": CapabilitiesConfig,
        "GeminiAPIEndpoint": GeminiAPIEndpoint,
        "GeminiModelOptions": GeminiModelOptions,
        "Image": Image,
        "ModelTarget": ModelTarget,
        "ModelType": ModelType,
        "ThinkingLevel": ThinkingLevel,
        "policy": policy,
    }


def _load_sdk() -> dict[str, Any] | None:
    """惰性导入 SDK；未安装返回 None（调用方降级）。测试可 monkeypatch。

    失败结果**不再永久缓存**：以前一次失败就被钉死到进程结束，装好依赖也只能
    重启才生效，日志还会一直说「未安装」。现在隔 `ANTIGRAVITY_SDK_RETRY` 秒
    允许重试一次，装完包最多等一个 TTL 就自己切过去（同时不会每条消息都试）。
    """
    global _SDK_CACHE, _SDK_LOADED, _SDK_LAST_TRY
    if _SDK_LOADED and _SDK_CACHE is not None:
        return _SDK_CACHE
    now = time.monotonic()
    retry_after = float(getattr(Config, "ANTIGRAVITY_SDK_RETRY", 60.0) or 0.0)
    if _SDK_LOADED and (now - _SDK_LAST_TRY) < retry_after:
        return None
    _SDK_LOADED = True
    _SDK_LAST_TRY = now
    _SDK_CACHE = _import_sdk()
    return _SDK_CACHE


# ── 配置组装 ─────────────────────────────────────────────


def _thinking_level(sdk: dict[str, Any]) -> Any:
    name = str(getattr(Config, "ANTIGRAVITY_THINKING", "medium")).lower()
    table = {
        "minimal": "MINIMAL",
        "low": "LOW",
        "medium": "MEDIUM",
        "high": "HIGH",
        "xhigh": "EXTRA_HIGH",
    }
    attr = table.get(name, "MEDIUM")
    return getattr(sdk["ThinkingLevel"], attr, None)


def _model_target(sdk: dict[str, Any], *, thinking: bool) -> Any:
    """带思考档的 ModelTarget；构造失败就退回模型名字符串。"""
    name = getattr(Config, "ANTIGRAVITY_MODEL", "gemini-4-hydrogen")
    try:
        options = sdk["GeminiModelOptions"](
            thinking_level=_thinking_level(sdk) if thinking else None,
        )
        return sdk["ModelTarget"](
            name=name,
            types=[sdk["ModelType"].TEXT],
            endpoint=sdk["GeminiAPIEndpoint"](options=options),
        )
    except Exception:
        logger.debug("ModelTarget 构造失败，退回字符串模型名", exc_info=True)
        return name


def _ensure_dirs() -> tuple[str, str]:
    for path in (_WORKSPACE_DIR, _SAVE_DIR, _APP_DATA_DIR):
        os.makedirs(path, exist_ok=True)
    return _WORKSPACE_DIR, _SAVE_DIR


def _prune_sessions(keep: int = _KEEP_SESSIONS) -> None:
    """SDK 每次调用都会在 save_dir 留轨迹，自己从不清理；这里限量。"""
    try:
        entries = [
            os.path.join(_SAVE_DIR, name)
            for name in os.listdir(_SAVE_DIR)
        ]
        if len(entries) <= keep:
            return
        entries.sort(key=lambda p: os.path.getmtime(p))
        for path in entries[: len(entries) - keep]:
            if os.path.isdir(path):
                shutil.rmtree(path, ignore_errors=True)
            else:
                try:
                    os.remove(path)
                except OSError:
                    pass
    except OSError:
        logger.debug("antigravity 轨迹清理失败", exc_info=True)


def _guard_policies(sdk: dict[str, Any], tool_names: list[str]) -> list[Any]:
    """默认拒绝一切，只放行我们自己的工具名。"""
    policy = sdk["policy"]
    rules: list[Any] = [policy.deny_all()]
    for name in tool_names:
        rules.append(policy.allow(name))
    return rules


def _build_config(
    sdk: dict[str, Any],
    *,
    system_text: str,
    tools: list[Any] | None,
    thinking: bool,
    budget: dict[str, int] | None = None,
) -> Any:
    workspace, save_dir = _ensure_dirs()
    tool_names = [getattr(t, "__name__", "") for t in (tools or [])]
    # enabled_tools=[] 是唯一能真正把内置工具从模型上下文里摘掉的方式：
    # 默认（capabilities=None）是 11 个内置工具全开、只拦 run_command。
    cfg_kwargs: dict[str, Any] = {
        "system_instructions": system_text or None,
        "model": _model_target(sdk, thinking=thinking),
        "api_key": Config.GEMINI_API_KEY,
        "tools": list(tools or []),
        "policies": _guard_policies(sdk, tool_names),
        "capabilities": sdk["CapabilitiesConfig"](
            enabled_tools=[],
            enable_subagents=False,
        ),
        "workspaces": [workspace],
        "save_dir": save_dir,
        "app_data_dir": _APP_DATA_DIR,
    }
    if budget:
        cfg_kwargs["budget_config"] = sdk["BudgetConfig"](**budget)
    return sdk["LocalAgentConfig"](**cfg_kwargs)


# ── 同步桥接 ─────────────────────────────────────────────


def _usage_from(resp: Any) -> dict[str, Any]:
    """SDK 的 UsageMetadata → OpenAI 形状，ai_metrics 不用改就能统计。"""
    try:
        meta = resp.usage_metadata
    except Exception:
        meta = None
    if meta is None:
        return {}
    prompt = int(getattr(meta, "prompt_token_count", 0) or 0)
    cached = int(getattr(meta, "cached_content_token_count", 0) or 0)
    candidates = int(getattr(meta, "candidates_token_count", 0) or 0)
    thoughts = int(getattr(meta, "thoughts_token_count", 0) or 0)
    return {
        "usage": {
            "prompt_tokens": prompt,
            "completion_tokens": candidates + thoughts,
            "completion_tokens_details": {"reasoning_tokens": thoughts},
            "prompt_cache_hit_tokens": cached,
            "prompt_cache_miss_tokens": max(0, prompt - cached),
        }
    }


async def _run_agent(cfg: Any, prompt: Any, timeout: float,
                     out: dict[str, Any]) -> None:
    Agent = out["sdk"]["Agent"]
    try:
        async with Agent(cfg) as agent:
            resp = await agent.chat(prompt)
            text = await resp.text()
            out["text"] = text or ""
            out["usage"] = _usage_from(resp)
            stop = getattr(resp, "stop_reason", None)
            out["stop_reason"] = str(getattr(stop, "value", stop) or "")
    except asyncio.CancelledError:
        out["error"] = "timeout"
        raise
    except Exception as exc:  # 业务层只看 error 文案
        out["error"] = f"{type(exc).__name__}: {exc}"


def run(
    *,
    system_text: str,
    prompt: Any,
    tools: list[Any] | None = None,
    thinking: bool = False,
    budget: dict[str, int] | None = None,
    timeout: float | None = None,
) -> tuple[str, dict[str, Any], str]:
    """同步跑一次 Agent。返回 (text, usage, error)；error 非空表示失败。

    锁保证同一时刻只有一个 harness 进程；等不到锁或线程超时不回收就直接
    报错降级，不把主线程拖住。
    """
    global _WEDGED
    sdk = _load_sdk()
    if sdk is None:
        return "", {}, _UNAVAILABLE
    if _WEDGED:
        return "", {}, "antigravity harness 已判定卡死"
    if not getattr(Config, "GEMINI_API_KEY", ""):
        return "", {}, "缺少 GEMINI_API_KEY"

    wait = max(1, int(getattr(Config, "ANTIGRAVITY_LOCK_WAIT", 30)))
    acquired = _AGENT_LOCK.acquire(timeout=wait)
    if not acquired:
        return "", {}, "antigravity 正忙（harness 串行）"
    try:
        _prune_sessions()
        cfg = _build_config(
            sdk, system_text=system_text, tools=tools,
            thinking=thinking, budget=budget,
        )
        limit = float(timeout or getattr(Config, "ANTIGRAVITY_TIMEOUT", 150))
        out: dict[str, Any] = {"sdk": sdk, "text": "", "usage": {}, "error": ""}
        done = threading.Event()

        def _worker() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(
                    asyncio.wait_for(_run_agent(cfg, prompt, limit, out), timeout=limit)
                )
            except asyncio.TimeoutError:
                out["error"] = out.get("error") or "timeout"
            except Exception as exc:
                out["error"] = out.get("error") or f"{type(exc).__name__}: {exc}"
            finally:
                try:
                    loop.close()
                except Exception:
                    logger.debug("antigravity 事件循环关闭失败", exc_info=True)
                done.set()

        thread = threading.Thread(target=_worker, name="antigravity-agent", daemon=True)
        thread.start()
        # 事件循环内已 wait_for；这里再留一点收尾时间给 harness kill+reap。
        grace = min(60.0, max(10.0, limit * 0.2))
        if not done.wait(limit + grace):
            _WEDGED = True
            logger.error(
                "antigravity harness 超过 %.0fs 未退出，判定卡死并停止使用"
                "（重启容器恢复）", limit + grace,
            )
            return "", {}, "timeout"
        return out.get("text", ""), out.get("usage", {}) or {}, out.get("error", "")
    except Exception as exc:
        # 配置校验（pydantic / mime / 参数）出错也走这里：业务层只该看到错误
        # 文案，不该被 provider 的异常打断。
        logger.exception("antigravity 调用失败（配置或运行时异常）")
        return "", {}, f"{type(exc).__name__}: {exc}"
    finally:
        _AGENT_LOCK.release()


# ── quick_chat ───────────────────────────────────────────


def _quick_count_now() -> int:
    now = time.time()
    cutoff = now - 3600
    with _QUICK_LOCK:
        _QUICK_CALLS[:] = [ts for ts in _QUICK_CALLS if ts >= cutoff]
        return len(_QUICK_CALLS)


def _quick_take() -> bool:
    """占一个 quick_chat 额度；超限返回 False（调用方降级）。"""
    limit = int(getattr(Config, "QUICK_CHAT_HOURLY_LIMIT", 0) or 0)
    now = time.time()
    cutoff = now - 3600
    with _QUICK_LOCK:
        _QUICK_CALLS[:] = [ts for ts in _QUICK_CALLS if ts >= cutoff]
        if limit and len(_QUICK_CALLS) >= limit:
            return False
        _QUICK_CALLS.append(now)
        return True


def quick_chat(
    system_text: str,
    user_text: str,
    *,
    thinking: bool = False,
    timeout: float | None = None,
    max_output_tokens: int | None = None,
) -> tuple[str | None, dict[str, Any], str]:
    """后台单轮调用。超限/失败返回 (None, {}, error)，业务按现有逻辑降级。"""
    if not _quick_take():
        return None, {}, "quick_chat 每小时上限已用尽"
    budget = None
    if max_output_tokens and int(max_output_tokens) > 0:
        budget = {"max_output_tokens": int(max_output_tokens)}
    text, usage, error = run(
        system_text=system_text,
        prompt=user_text,
        tools=None,
        thinking=thinking,
        budget=budget,
        timeout=timeout or min(90, getattr(Config, "ANTIGRAVITY_TIMEOUT", 150)),
    )
    if error:
        return None, usage, error
    return text.strip(), usage, ""


# ── 主对话 ───────────────────────────────────────────────


def build_prompt(history: list[dict[str, Any]] | None,
                 user_text: str) -> str:
    """SDK 的 chat() 只吃一条 prompt，历史在这里拼成对话记录。"""
    lines: list[str] = []
    for message in history or []:
        if not isinstance(message, dict):
            continue
        content = str(message.get("content") or "").strip()
        if not content:
            continue
        role = message.get("role")
        label = "Kiriko" if role == "assistant" else "对方"
        lines.append(f"{label}: {content}")
    lines.append(f"对方: {user_text}")
    return "\n".join(lines)


def _make_tool_wrappers(sdk: dict[str, Any], ai_server: Any,
                        specs: list[dict[str, Any]]) -> list[Any]:
    """把 OpenAI 风格的 schema 包成带原样的 ToolWithSchema。"""
    routes = getattr(ai_server, "tool_routes", {}) or {}
    made: list[Any] = []
    for spec in specs or []:
        if not isinstance(spec, dict):
            continue
        fn_spec = spec.get("function") if "function" in spec else spec
        name = (fn_spec or {}).get("name") or ""
        handler = routes.get(name)
        if not name or handler is None:
            continue
        params = (fn_spec or {}).get("parameters") or {
            "type": "object", "properties": {}, "required": [],
        }

        def _invoke(_name: str = name, _handler: Callable[..., Any] = handler,
                    **kwargs: Any) -> str:
            return _dispatch(ai_server, _name, _handler, kwargs)

        # 名称和描述给 harness 看；schema 由 ToolWithSchema 原样下发。
        _invoke.__name__ = name
        _invoke.__doc__ = (fn_spec or {}).get("description") or name
        try:
            made.append(sdk["ToolWithSchema"](_invoke, params))
        except Exception:
            logger.exception("包装工具 %s 失败，跳过", name)
    return made


def _dispatch(ai_server: Any, name: str, handler: Callable[..., Any],
              kwargs: dict[str, Any]) -> str:
    """执行一个工具：复用现有 handler(robot, ai) 契约。"""
    call = {
        "id": f"ag_{name}_{int(time.time() * 1000)}",
        "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(kwargs, ensure_ascii=False),
        },
    }
    robot = getattr(ai_server, "robot", None)
    with _TOOL_LOCK:
        ai_server.ai_message = {"tool_calls": [call]}
        ai_server.tool_result_text = ""
        try:
            handler(robot, ai_server)
        except Exception as exc:
            logger.exception("antigravity 工具 %s 执行失败", name)
            return f"{name} 执行失败：{type(exc).__name__}"
        finally:
            getattr(ai_server, "provider_tool_calls", []).append(call)
            ai_server.ai_message = {}

    if name in (getattr(ai_server, "self_contained_tools", set()) or set()):
        ai_server.provider_self_contained = True
        return "已直接把结果回复给用户，不需要重复发送。"

    return (getattr(ai_server, "tool_result_text", "")
            or getattr(ai_server, "user_text", "")
            or "已处理")


def chat(ai_server: Any) -> tuple[str, dict[str, Any], str]:
    """主对话：Agent 内部完成工具循环，返回最终文本。"""
    sdk = _load_sdk()
    if sdk is None:
        return "", {}, _UNAVAILABLE
    try:
        tools = _make_tool_wrappers(
            sdk, ai_server, getattr(ai_server, "tools", []) or [],
        )
    except Exception as exc:
        logger.exception("antigravity 工具包装失败")
        return "", {}, f"{type(exc).__name__}: {exc}"
    prompt = build_prompt(getattr(ai_server, "history_list", []) or [],
                          getattr(ai_server, "user_text", "") or "")
    budget: dict[str, int] = {}
    model_calls = int(getattr(Config, "ANTIGRAVITY_MAX_MODEL_CALLS", 12) or 0)
    tool_calls = int(getattr(Config, "ANTIGRAVITY_MAX_TOOL_CALLS", 8) or 0)
    if model_calls:
        budget["max_model_calls"] = model_calls
    if tool_calls:
        budget["max_tool_calls"] = tool_calls
    text, usage, error = run(
        system_text=getattr(ai_server, "system_text", "") or "",
        prompt=prompt,
        tools=tools,
        thinking=str(getattr(ai_server, "thinking_type", "disabled")) == "enabled",
        budget=budget or None,
    )
    return text, usage, error


# ── Vision ───────────────────────────────────────────────


def vision(image_bytes: bytes, mime_type: str, prompt: str,
           *, timeout: float | None = None) -> tuple[str | None, dict[str, Any], str]:
    """单张图片理解：走 Image(data=, mime_type=)，不传 URL。"""
    sdk = _load_sdk()
    if sdk is None:
        return None, {}, _UNAVAILABLE
    try:
        image = sdk["Image"](data=image_bytes, mime_type=mime_type)
    except Exception as exc:
        return None, {}, f"图片格式不受支持：{type(exc).__name__}"
    text, usage, error = run(
        system_text="",
        prompt=[prompt, image],
        tools=None,
        thinking=False,
        timeout=timeout or 60,
    )
    if error:
        return None, usage, error
    return text.strip(), usage, ""


def provider_label() -> str:
    """metrics 里记谁在干活；不可用时也如实标出来。

    `openai` 指「开关选了通用 OpenAI 兼容网关」——它不是 antigravity，
    走的是 HTTP 那条路，但能力集与 DeepSeek 不同，所以要如实报出名字。
    """
    configured = str(getattr(Config, "AI_PROVIDER", "deepseek")).strip().lower()
    if configured == "openai":
        return "openai"
    if not enabled():
        return "deepseek"
    return "antigravity" if available() else "deepseek"
