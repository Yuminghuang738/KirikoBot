from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

import markdown
import requests
from requests.adapters import HTTPAdapter, Retry

import ai_capabilities
import ai_metrics
import ai_proxy
import antigravity_provider
import gemini_provider
from config import Config

logger = logging.getLogger(__name__)


def _resolve_chat_url(base: str | None) -> str:
    """把 AI_BASE_URL 归一化成完整的 chat/completions 地址。

    允许四种写法，换网关时不用教用户填哪一种：
      https://api.deepseek.com                    → …/chat/completions
      https://host/v1                             → …/v1/chat/completions
      https://host/v1/chat/completions            → 原样
      https://host/v1/                             → …/v1/chat/completions
    """
    url = (base or "").strip().rstrip("/")
    if not url:
        return ""
    if url.endswith("/chat/completions"):
        return url
    return f"{url}/chat/completions"


def quick_chat(
    system_text: str,
    user_text: str,
    *,
    max_tokens: int = 500,
    temperature: float = 0.0,
    thinking: bool = False,
    timeout: int | None = None,
    model: str | None = None,
    source: str = "quick",
) -> str | None:
    """Single-turn DeepSeek call for background jobs.

    The judge and profile services each used to hand-roll their
    own request. That is exactly how the `thinking` parameter ended up missing
    in three of them (silently defaulting to the expensive `high` effort), and
    every new global setting had to be added in four places. They all route
    through here now; tools/history are not involved.

    Returns the assistant text, or None when the call fails.
    """
    if antigravity_provider.available():
        started = time.perf_counter()
        text, usage, error = antigravity_provider.quick_chat(
            system_text, user_text, thinking=thinking, timeout=timeout,
            max_output_tokens=max_tokens,
        )
        ai_metrics.record(
            source=source, kind="quick",
            model=Config.ANTIGRAVITY_MODEL, provider="antigravity",
            latency_ms=(time.perf_counter() - started) * 1000,
            usage=usage, success=not error, error=error,
        )
        # 超限 / 失败一律 None：业务本来就是「拿不到就走默认值」。
        return text if not error else None

    messages: list[dict[str, Any]] = []
    if system_text:
        messages.append({"role": "system", "content": system_text})
    messages.append({"role": "user", "content": user_text})

    payload: dict[str, Any] = {
        "messages": messages,
        "model": model or Config.AI_MODEL,
        **ai_capabilities.reasoning_param(
            thinking, caps=ai_capabilities.background_caps()),
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stream": False,
    }

    started = time.perf_counter()
    try:
        # 后台任务一律直连网关：ai_proxy.post 关掉 trust_env，环境里残留的
        # HTTPS_PROXY 不会把它送出境。
        resp = ai_proxy.post(
            _resolve_chat_url(Config.AI_BASE_URL),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {Config.AI_API_KEY}",
            },
            json=payload,
            timeout=timeout or Config.REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json()
        ai_metrics.record(
            source=source, kind="quick", model=payload["model"],
            provider=ai_capabilities.background_caps().name,
            latency_ms=(time.perf_counter() - started) * 1000,
            usage=data, success=True,
        )
        return (data["choices"][0]["message"].get("content") or "").strip()
    except requests.RequestException as exc:
        logger.info("quick_chat: API unavailable")
        ai_metrics.record(source=source, kind="quick", model=payload["model"],
                          provider=ai_capabilities.background_caps().name,
                          latency_ms=(time.perf_counter() - started) * 1000,
                          success=False, error=f"{type(exc).__name__}: {exc}")
        return None
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        logger.exception("quick_chat: unexpected response shape")
        ai_metrics.record(source=source, kind="quick", model=payload["model"],
                          provider=ai_capabilities.background_caps().name,
                          latency_ms=(time.perf_counter() - started) * 1000,
                          success=False, error=f"{type(exc).__name__}: {exc}")
        return None


class AiServer:
    def __init__(
        self,
        system_text: str,
        user_text: str,
        history_list: list[dict[str, Any]] | None = None,
        tools: list[dict[str, Any]] | None = None,
        model_type: str | None = None,
        thinking_type: str = "disabled",
        reasoning_effort: str | None = None,
    ) -> None:
        if history_list is None:
            history_list = []
        if tools is None:
            tools = []

        self.system_text = system_text
        self.user_text = user_text
        # 默认值在调用时现读 Config：写进签名会在 import 时把当时的模型名 /
        # 档位钉死，切 provider 之后整条进程还在按旧值记账。
        self.model_type = model_type or Config.AI_MODEL
        self.thinking_type = thinking_type
        self.reasoning_effort = reasoning_effort or Config.AI_REASONING_EFFORT
        self.history_list = history_list
        self.tools = tools

        self.ai_message: dict[str, Any] = {}
        self.ai_text: str = ""
        self.airesponse_tool_id: str = ""
        self.airesponse_tool_calls: list[dict[str, Any]] = []
        self.tool_results: list[dict[str, Any]] = []
        self.reasoning_content: str = ""

        # Metrics attribution. `source` distinguishes the chat path from tool
        # flows that reuse AiServer (tarot, @member...);
        # callers may override both.
        self.source: str = "chat"
        self.group_id: str = ""

        # 这一轮**实际**是谁答的：provider 层记真值，记账优先用它（回落时就是
        # 回落后的那个）。取不到时由记账方自己回落或留空——宁可不写归属，
        # 也不写错的归属。
        self.answered_provider: str = ""
        self.answered_model: str = ""
        self.answered_fallback: str = ""

        # antigravity provider 用：工具回调需要 robot，工具执行完的调用记录
        # 也要交回 main 记账（provider 内部跑完了 SDK 的工具循环）。
        self.robot: Any = None
        self.tool_routes: dict[str, Any] = {}
        self.self_contained_tools: set[str] = set()
        self.provider_tool_calls: list[dict[str, Any]] = []
        self.provider_self_contained: bool = False
        self.last_usage: dict[str, Any] = {}

    def _record(self, kind: str, started: float, data: dict[str, Any] | None = None,
                success: bool = True, error: str = "") -> None:
        ai_metrics.record(
            source=self.source, kind=kind, model=self.model_type,
            group_id=self.group_id, provider=ai_capabilities.active_provider_name(),
            latency_ms=(time.perf_counter() - started) * 1000,
            usage=data, success=success, error=error,
        )

    @staticmethod
    def _create_session() -> requests.Session:
        session = requests.Session()
        # 不回落到环境里的 HTTPS_PROXY：出境与否只由 ai_proxy 决定。
        session.trust_env = False
        retry_strategy = Retry(
            total=Config.MAX_RETRIES,
            backoff_factor=1.0,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods={"POST"},
        )
        adapter = HTTPAdapter(max_retries=retry_strategy)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        return session

    def bind_tools(self, robot: Any, routes: dict[str, Any],
                   self_contained: set[str] | None = None) -> None:
        """把工具回调交给 antigravity provider（deepseek 路径不读这些字段）。

        SDK 的 Agent 自己在内部跑工具循环，所以它需要 robot 和 ROUTES；
        签名不变是因为这些是可选属性，老调用方不设置也照旧工作。
        """
        self.robot = robot
        self.tool_routes = dict(routes or {})
        self.self_contained_tools = set(self_contained or set())

    def ai_request(self) -> None:
        # Reset to prevent stale tool_calls from leaking into history on error
        self.ai_message = {}
        self.ai_text = ""
        self.airesponse_tool_calls = []
        self.airesponse_tool_id = ""
        self.provider_tool_calls = []
        self.provider_self_contained = False

        if antigravity_provider.available():
            self._antigravity_request()
            return

        # 主对话第一跳：Gemini。**每一轮只发这一次**——免费档 5 次/分钟，多打
        # 一次就是群聊卡死。工具调用和回复文本在同一条响应里回来，执行完工具就
        # 直接用那段 content（见 follow_up_request），绝不把工具结果再喂回去。
        if ai_capabilities.gemini_active():
            message, error = gemini_provider.request(self)
            if not error:
                self._accept_gemini(message)
                return
            # 静默回落：换成后台那条链路重发一次，用户不该看到报错，但日志里
            # 必须留下「这一轮其实是后台答的」——否则线上体感变慢查不出来。
            logger.warning(
                "provider_fallback=gemini→background error=%s source=%s group=%s",
                error, self.source, self.group_id,
            )
            # 这一轮其实是后台答的：归属必须改成后台，否则会被记成 Gemini，
            # 面板上就是「Gemini 的回复」顶着网关的模型名。
            self.answered_provider = ai_capabilities.background_caps().name
            self.answered_model = Config.AI_MODEL
            self.answered_fallback = f"gemini:{error}"

        request_dict: dict[str, Any] = {
            "messages": [
                {"content": self.system_text, "role": "system"},
                *self.history_list,
                {"content": self.user_text, "role": "user"},
            ],
            "model": self.model_type,
            **ai_capabilities.reasoning_param(
                self.thinking_type == "enabled", effort=self.reasoning_effort,
                caps=ai_capabilities.background_caps()),
            "response_format": {"type": "text"},
            "max_tokens": 6000,
            "frequency_penalty": 0,
            "presence_penalty": 0,
            "temperature": 0,
            "top_p": 0.9,
            "stop": None,
            "stream": False,
            "stream_options": None,
            "logprobs": False,
            "top_logprobs": None,
        }
        # 后端不声明工具能力时连 schema 都不发：沙箱型后端会直接拒掉带 tools
        # 的请求，而发了却用不了等于让模型调一个注定失败的工具。
        gateway_caps = (
            ai_capabilities.background_caps() if ai_capabilities.gemini_active()
            else ai_capabilities.current()
        )
        if gateway_caps.supports_tools and self.tools:
            request_dict["tools"] = self.tools
            request_dict["tool_choice"] = "auto"

        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {Config.AI_API_KEY}",
        }

        session = self._create_session()
        started = time.perf_counter()

        try:
            logger.debug("DeepSeek request: %s", json.dumps(request_dict, ensure_ascii=False))
            response = session.post(
                _resolve_chat_url(Config.AI_BASE_URL),
                headers=headers,
                data=json.dumps(request_dict),
                timeout=Config.REQUEST_TIMEOUT,
            )
            response.raise_for_status()
        except requests.exceptions.Timeout:
            logger.error("DeepSeek API request timed out after %ss", Config.REQUEST_TIMEOUT)
            self._record("chat", started, success=False, error="Timeout")
            self.ai_text = "抱歉，AI思考时间有点长，请稍后再试~"
            return
        except requests.exceptions.ConnectionError as e:
            logger.exception("DeepSeek API connection error")
            self._record("chat", started, success=False, error=f"ConnectionError: {e}")
            self.ai_text = "抱歉，网络连接出现了问题，请稍后再试~"
            return
        except requests.exceptions.HTTPError as e:
            logger.error("DeepSeek API HTTP error: %s", e)
            status_code = e.response.status_code if e.response is not None else None
            # Log response body for debugging
            if e.response is not None:
                try:
                    logger.error("DeepSeek error body: %s", e.response.text[:500])
                except Exception:
                    logger.debug("ai_server.ai_request 忽略了异常", exc_info=True)
            if status_code == 401:
                self.ai_text = "抱歉，AI服务配置有问题，请联系管理员~"
            elif status_code == 429:
                self.ai_text = "抱歉，AI服务请求太频繁了，请稍后再试~"
            elif status_code in (500, 502, 503, 504):
                self.ai_text = "抱歉，AI服务暂时不可用，请稍后再试~"
            else:
                self.ai_text = f"抱歉，AI服务返回了异常状态({status_code})，请稍后再试~"
            self._record("chat", started, success=False, error=f"HTTP {status_code}")
            return
        except Exception as e:
            logger.exception("Unexpected error during DeepSeek API request")
            self._record("chat", started, success=False, error=f"{type(e).__name__}: {e}")
            self.ai_text = "抱歉，处理请求时遇到了问题，请稍后再试~"
            return

        try:
            response_data = response.json()
        except (json.JSONDecodeError, ValueError):
            logger.error("DeepSeek API returned non-JSON response: %s", response.text[:500])
            self._record("chat", started, success=False, error="non-JSON response")
            self.ai_text = "抱歉，AI服务返回了异常数据，请稍后再试~"
            return

        try:
            self.ai_message = response_data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            logger.error("Unexpected DeepSeek response structure: %s", json.dumps(response_data, ensure_ascii=False)[:500])
            if "error" in response_data:
                logger.error("DeepSeek API error: %s", response_data["error"])
            self._record("chat", started, success=False, error="unexpected response shape")
            self.ai_text = "抱歉，AI服务返回了意外的数据格式，请稍后再试~"
            return

        self._record("chat", started, data=response_data, success=True)

        # Capture thinking chain for logging/frontend display
        self.reasoning_content = self.ai_message.get("reasoning_content", "") or ""

        raw_content = self.ai_message.get("content", "")
        try:
            self.ai_text = self._format_for_qq(raw_content)
        except Exception:
            logger.exception("Failed to process markdown content")
            self.ai_text = raw_content

    def _accept_gemini(self, message: dict[str, Any]) -> None:
        """收下 Gemini 的第一条响应。

        `content` 和 `tool_calls` 可以同时存在：那段文本就是这一轮要发给群里的
        话，工具由 `main.py` 接着执行。这条路径**不再发第二个请求**，所以文案
        在这里就落到 `ai_text`，`follow_up_request` 看到它非空就直接返回。
        """
        self.ai_message = message
        # Gemini 不回传 reasoning_content，也不接受把它喂回去；留着上一个后端的
        # 残留只会污染日志和 explain_self。
        self.reasoning_content = ""
        raw_content = message.get("content") or ""
        try:
            self.ai_text = self._format_for_qq(raw_content)
        except Exception:
            logger.exception("Failed to process markdown content")
            self.ai_text = raw_content
        # 归属：这一轮是 Gemini 答的。不写的话记账读到的是 `model_type`（网关
        # 模型），面板会把 Gemini 的回复标成 DS-4.1——正好违反用户的要求。
        #
        # `model_type` 不动：它只管**发出去的请求**用哪个模型。后台补话那条路
        # 打的是网关，要是这里把它换成 Gemini 的模型名，工具轮补话就会拿一个
        # 网关没有的模型去请求（400/404，用户这一轮收不到回复，日志还正常）。
        self.answered_provider = "gemini"
        self.answered_model = Config.GEMINI_MODEL

    def _antigravity_request(self) -> None:
        """主对话走 SDK：Agent 内部完成工具循环，这里只收最终文本。"""
        started = time.perf_counter()
        try:
            text, usage, error = antigravity_provider.chat(self)
        except Exception as exc:   # provider 自身的最后一道闸
            logger.exception("antigravity provider 抛出未处理异常")
            text, usage, error = "", {}, f"{type(exc).__name__}: {exc}"
        self.last_usage = usage or {}
        if error:
            self._record("chat", started, data=usage or None,
                         success=False, error=error)
            self.ai_text = self._antigravity_error_text(error)
            return
        self._record("chat", started, data=usage or None, success=True)
        if self.provider_self_contained:
            # 自回工具（塔罗/点歌/表情包…）已经自己发过消息，再发一遍就重复
            self.ai_text = ""
            return
        self.ai_text = self._format_for_qq(text) if text else ""

    @staticmethod
    def _antigravity_error_text(error: str) -> str:
        low = (error or "").lower()
        if "timeout" in low:
            return "抱歉，AI思考时间有点长，请稍后再试~"
        if "正忙" in error:
            return "抱歉，这边正忙着呢，等一下再说~"
        if "额度" in error or "quota" in low:
            return "抱歉，AI用量暂时到上限了，等一会儿再试~"
        if "key" in low:
            return "抱歉，AI服务配置有问题，请联系管理员~"
        return "抱歉，AI服务暂时不可用，请稍后再试~"

    def add_tool_result(self, tool_call_id: str, result: str) -> None:
        self.tool_results.append({"tool_call_id": tool_call_id, "content": result})

    def follow_up_request(self, original_tool_calls: list[dict[str, Any]]) -> None:
        """Send a follow-up request with tool call results injected into messages.
        This enables multi-turn conversation where the AI incorporates tool results."""
        if antigravity_provider.available():
            # SDK 的 Agent 自己循环到最终答复，不需要第二条 follow-up。
            return
        if ai_capabilities.gemini_active():
            # 主对话是 Gemini：响应里已经带了要发的话，就直接用它，**不再发请求**。
            # 一轮里对 Gemini 只允许一次调用（免费档 5 次/分钟）。
            if (self.ai_text or "").strip():
                logger.info(
                    "followup_provider=gemini(inline) tools=%d",
                    len(original_tool_calls),
                )
                return
            # 只有工具确实要一句措辞、而 Gemini 那条响应里没有文本时，才由后台
            # 后端补这一句。混合情况要能在日志里数出来。
            logger.info(
                "followup_provider=background tools=%d", len(original_tool_calls)
            )
            # 这一句是后台后端补的：归属跟着后台走，别顶着 Gemini 的名字。
            self.answered_provider = ai_capabilities.background_caps().name
            self.answered_model = Config.AI_MODEL
        # Capture original message fields before resetting. reasoning_content MUST be
        # passed back to the API when thinking mode is enabled, or DeepSeek returns 400.
        original_content = self.ai_message.get("content", "")
        original_reasoning = self.ai_message.get("reasoning_content", "")
        self.ai_message = {}
        self.ai_text = ""

        # Build messages: system + history + user + assistant(tool_calls) + tool_results
        assistant_msg: dict[str, Any] = {"role": "assistant", "tool_calls": original_tool_calls}
        # 严格厂商收到私有字段会 400：只有对方声明支持才回传。
        if original_reasoning and ai_capabilities.background_caps().supports_reasoning_passthrough:
            assistant_msg["reasoning_content"] = original_reasoning
        if original_content:
            assistant_msg["content"] = original_content
        follow_up_messages: list[dict[str, Any]] = [
            {"content": self.system_text, "role": "system"},
            *self.history_list,
            {"content": self.user_text, "role": "user"},
            assistant_msg,
        ]
        for tr in self.tool_results:
            follow_up_messages.append({"role": "tool", **tr})

        request_dict: dict[str, Any] = {
            "messages": follow_up_messages,
            # 发送模型：这条路打的是后台网关，永远是网关那一档。主对话是 Gemini
            # 时 `answered_model` 才是 Gemini，别把两个语义混回一个字段。
            "model": self.model_type,
            **ai_capabilities.reasoning_param(
                self.thinking_type == "enabled", effort=self.reasoning_effort,
                caps=ai_capabilities.background_caps()),
            "max_tokens": 6000,
            "frequency_penalty": 0,
            "presence_penalty": 0,
            "temperature": 0,
            "top_p": 0.9,
            "stream": False,
        }

        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {Config.AI_API_KEY}",
        }

        session = self._create_session()
        started = time.perf_counter()

        try:
            logger.debug("Follow-up request: %s", json.dumps(request_dict, ensure_ascii=False))
            response = session.post(
                _resolve_chat_url(Config.AI_BASE_URL),
                headers=headers,
                data=json.dumps(request_dict),
                timeout=Config.REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            response_data = response.json()
            self._record("followup", started, data=response_data, success=True)
            self.ai_message = response_data["choices"][0]["message"]
            self.reasoning_content = self.ai_message.get("reasoning_content", "") or ""
            raw_content = self.ai_message.get("content", "")
            self.ai_text = self._format_for_qq(raw_content)
        except requests.exceptions.HTTPError as e:
            error_body = ""
            if e.response is not None:
                try:
                    error_body = e.response.text[:1000]
                except Exception:
                    logger.debug("ai_server.follow_up_request 忽略了异常", exc_info=True)
            status = e.response.status_code if e.response is not None else "?"
            logger.error("Follow-up HTTP %s: %s", status, error_body)
            self._record("followup", started, success=False, error=f"HTTP {status}")
            self.ai_text = ""
        except Exception as e:
            logger.exception("Follow-up AI request failed")
            self._record("followup", started, success=False, error=f"{type(e).__name__}: {e}")
            self.ai_text = ""

    @staticmethod
    def vision_analyze(image_url_or_path: str, prompt: str = "", response_format: str = "text", max_tokens: int = 300, temperature: float = 0, source: str = "vision") -> str | None:
        """Analyze an image via DeepSeek's vision model.

        Uses the same endpoint and token as the chat model
        (Config.AI_BASE_URL + Config.AI_API_KEY) with Config.VISION_MODEL.
        Supports HTTP URLs and local file paths (via base64 data URI).
        Downloads remote URLs locally to avoid CDN access issues.
        Returns the API response content string, or None if vision is unavailable.
        """
        if not Config.VISION_ENABLED:
            logger.debug("Vision disabled (set VISION_ENABLED=1 in .env)")
            return None

        import base64
        import os as _os
        import tempfile

        # Determine content: if it's a remote URL, try downloading first
        local_path = None
        if image_url_or_path.startswith(("http://", "https://")):
            try:
                # 用户发来的图片 URL：直连、不读环境代理（ai_proxy.get 里
                # session.trust_env = False），只有 Google 生成式接口才出境。
                r = ai_proxy.get(image_url_or_path, timeout=10, stream=True)
                r.raise_for_status()
                ext = _os.path.splitext(image_url_or_path.split("?")[0])[1].lower() or ".png"
                if ext not in (".png", ".jpg", ".jpeg", ".gif", ".webp"):
                    ext = ".png"
                fd, local_path = tempfile.mkstemp(suffix=ext)
                with _os.fdopen(fd, "wb") as f:
                    for chunk in r.iter_content(8192):
                        f.write(chunk)
                image_url_or_path = local_path
            except Exception:
                logger.debug("ai_server.vision_analyze 忽略了异常", exc_info=True)

        # Strip file:// prefix if present (defense-in-depth)
        if image_url_or_path.startswith("file://"):
            image_url_or_path = image_url_or_path[7:]

        system_prompt = prompt if prompt else "描述此图片的内容和情绪，30字以内"
        if response_format == "json":
            system_prompt += " 输出必须是纯JSON格式，不要markdown代码块。"

        if antigravity_provider.available():
            result = AiServer._antigravity_vision(
                image_url_or_path, system_prompt, source=source,
            )
            if local_path:
                try:
                    _os.unlink(local_path)
                except Exception:
                    logger.debug("ai_server.vision_analyze 忽略了异常", exc_info=True)
            return result

        # Build image content
        if image_url_or_path.startswith(("http://", "https://", "data:")):
            image_content = {"type": "image_url", "image_url": {"url": image_url_or_path}}
        else:
            try:
                with open(image_url_or_path, "rb") as f:
                    data = f.read()
                ext = _os.path.splitext(image_url_or_path)[1].lower().lstrip(".")
                if ext == "jpg":
                    ext = "jpeg"
                elif ext not in ("png", "jpeg", "gif", "webp"):
                    ext = "png"
                b64 = base64.b64encode(data).decode()
                image_content = {"type": "image_url", "image_url": {"url": f"data:image/{ext};base64,{b64}"}}
            except Exception:
                if local_path:
                    try:
                        _os.unlink(local_path)
                    except Exception:
                        logger.debug("ai_server.vision_analyze 忽略了异常", exc_info=True)
                logger.exception("Unable to read image for vision analysis")
                return None

        payload: dict[str, Any] = {
            "model": Config.VISION_MODEL,
            "messages": [
                {"role": "user", "content": [
                    {"type": "text", "text": system_prompt},
                    image_content,
                ]},
            ],
            "max_tokens": max_tokens,
            "temperature": temperature,
            # Image understanding / sticker tagging needs no chain-of-thought;
            # leaving it on would silently run at the default `high` effort.
            **ai_capabilities.reasoning_param(
                False, caps=ai_capabilities.background_caps()),
        }

        session = AiServer._create_session()
        started = time.perf_counter()
        try:
            resp = session.post(
                _resolve_chat_url(Config.AI_BASE_URL),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {Config.AI_API_KEY}",
                },
                json=payload,
                timeout=45,
            )
            if not resp.ok:
                try:
                    err_body = resp.text[:500]
                except Exception:
                    err_body = "(unable to read)"
                logger.error("Vision API HTTP %s: %s", resp.status_code, err_body)
            resp.raise_for_status()
            vision_data = resp.json()
            ai_metrics.record(
                source=source, kind="vision", model=payload["model"],
                latency_ms=(time.perf_counter() - started) * 1000,
                usage=vision_data, success=True,
            )
            result = vision_data["choices"][0]["message"]["content"]
        except Exception as e:
            logger.exception("Vision API call failed")
            ai_metrics.record(
                source=source, kind="vision", model=Config.VISION_MODEL,
                latency_ms=(time.perf_counter() - started) * 1000,
                success=False, error=f"{type(e).__name__}: {e}",
            )
            result = None
        finally:
            if local_path:
                try:
                    _os.unlink(local_path)
                except Exception:
                    logger.debug("ai_server.vision_analyze 忽略了异常", exc_info=True)

        return result

    @staticmethod
    def _antigravity_vision(path_or_url: str, prompt: str, *,
                             source: str) -> str | None:
        """Vision 走 SDK：先读成 bytes，再用 Image(data=, mime_type=)。"""
        import os as _os

        started = time.perf_counter()
        try:
            with open(path_or_url, "rb") as f:
                data = f.read()
        except Exception:
            logger.exception("Vision: 无法读取图片 %r", path_or_url)
            return None
        ext = _os.path.splitext(path_or_url)[1].lower().lstrip(".")
        mime = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
                "gif": "image/gif", "webp": "image/webp"}.get(ext, "image/png")
        if mime == "image/gif":
            # SDK 的 Image 只收 bmp/jpeg/png/webp；GIF 转首帧 PNG 再送。
            try:
                import io as _io

                from PIL import Image as _PILImage
                with _PILImage.open(_io.BytesIO(data)) as frame:
                    buf = _io.BytesIO()
                    frame.convert("RGB").save(buf, format="PNG")
                    data, mime = buf.getvalue(), "image/png"
            except Exception:
                logger.exception("Vision: GIF 转 PNG 失败")
                return None
        text, usage, error = antigravity_provider.vision(data, mime, prompt)
        ai_metrics.record(
            source=source, kind="vision", model=Config.ANTIGRAVITY_MODEL,
            provider="antigravity", latency_ms=(time.perf_counter() - started) * 1000,
            usage=usage, success=not error, error=error,
        )
        return text if not error else None

    @staticmethod
    def vision_analyze_with_category(image_url_or_path: str) -> dict | None:
        """Single vision API call → description + emotion + category in JSON.

        Replaces the old two-step (vision → DeepSeek categorize) with one
        unified call. The vision model directly outputs structured JSON.

        Returns dict with keys: description, emotion, category.
        Returns None if vision is unavailable or the call fails.
        """
        from sticker_collector import STICKER_CATEGORIES

        cats = "、".join(sorted(c for c in STICKER_CATEGORIES if c != "未分类"))
        prompt = (
            "请详细描述这张图片/表情包的内容（主体、动作、场景、文字），以及传达的情绪。\n"
            f"从以下类别中选择最合适的分类：{cats}。\n"
            "以JSON格式输出，不要markdown代码块：\n"
            '{"description":"详细描述（30-50字）","emotion":"情绪","category":"分类"}'
        )
        result = AiServer.vision_analyze(image_url_or_path, prompt, response_format="json")
        if not result:
            return None
        try:
            data = json.loads(result)
        except (json.JSONDecodeError, ValueError):
            # Try stripping markdown fences
            cleaned = result.strip()
            if cleaned.startswith("```"):
                cleaned = cleaned.split("\n", 1)[-1].rsplit("\n", 1)[0]
            try:
                data = json.loads(cleaned)
            except (json.JSONDecodeError, ValueError):
                logger.warning("Vision API returned non-JSON for categorize: %s", result[:100])
                return None
        cat = data.get("category", "其他")
        if cat not in STICKER_CATEGORIES:
            cat = "其他"
        return {
            "description": data.get("description", ""),
            "emotion": data.get("emotion", ""),
            "category": cat,
        }

    @staticmethod
    def _format_for_qq(text: str) -> str:
        """Convert markdown to QQ-friendly plain text."""
        # Convert markdown to HTML then strip tags
        html = markdown.markdown(text, extensions=["extra"])
        plain = re.sub(r"<[^>]+>", "", html)

        # Replace markdown tables with simple list format
        plain = re.sub(r"^\|.*\|$", lambda m: m.group().replace("|", " · "), plain, flags=re.MULTILINE)
        # Collapse excessive newlines
        plain = re.sub(r"\n{3,}", "\n\n", plain)
        # Remove horizontal rules
        plain = re.sub(r"^[-*_]{3,}\s*$", "", plain, flags=re.MULTILINE)

        # Truncate if still too long for QQ
        if len(plain) > 2500:
            plain = plain[:2400] + "\n\n...（内容过长已截断）"

        return plain.strip()
