"""DeepSeek Harness (DSH) Bridge Client.

将复杂任务、代码编写/运行、深度分析与长程任务作为 Agent 工具桥接给本地 DSH 实例执行。
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import socket
import subprocess
import threading
from typing import Any

from config import Config

logger = logging.getLogger(__name__)


def _resolve_dsh_api_key() -> str:
    """提取给 DSH 使用的 API 密钥（与 Kiriko 统一使用同一凭证）。"""
    # 1. 优先读取已有的环境变量
    key = os.getenv("DEEPSEEK_API_KEY")
    if key and key.strip():
        return key.strip()

    # 2. 尝试从 ~/.dsh/.credentials.yaml 中读取
    cred_path = os.path.expanduser("~/.dsh/.credentials.yaml")
    if os.path.exists(cred_path):
        try:
            with open(cred_path, encoding="utf-8") as f:
                for line in f:
                    if "DEEPSEEK_API_KEY:" in line:
                        k = line.split("DEEPSEEK_API_KEY:", 1)[1].strip()
                        k = k.strip("} ").strip("\"'")
                        if k:
                            return k
        except Exception:
            logger.debug("从 credentials.yaml 读取 DEEPSEEK_API_KEY 失败", exc_info=True)

    # 3. 回退到 Config.DEEPSEEK_TOKEN（确保与 KirikoBot 完全对齐）
    return (Config.DEEPSEEK_TOKEN or "").strip()


def _resolve_base_url() -> str:
    """从 Config.DEEPSEEK_API 推出 API 根地址。"""
    api = (Config.DEEPSEEK_API or "https://api.deepseek.com").strip()
    for suffix in ("/v1/chat/completions", "/chat/completions"):
        if api.endswith(suffix):
            api = api[: -len(suffix)]
            break
    return api.rstrip("/")


def ensure_dsh_patch_file(workspace_dir: str) -> str:
    """动态生成与 KirikoBot 凭据与端点 100% 对齐的 DSH patch 文件。"""
    patch_file = os.path.join(workspace_dir, "auto_dsh_patch.yml")
    base_url = _resolve_base_url()
    model_name = Config.DEEPSEEK_MODEL or "deepseek-flash"

    # 如果存在用户显式指定的 DSH_PATCH_PATH 且文件存在，优先使用
    custom_patch = os.path.expanduser(Config.DSH_PATCH_PATH)
    if os.path.exists(custom_patch) and custom_patch != patch_file:
        return custom_patch

    patch_content = (
        f"- id: llm-deepseek\n"
        f"  name: \"@deepseek-ai/dsh-llm-deepseek-api-key\"\n"
        f"  config:\n"
        f"    baseURL: {base_url}\n"
        f"    apiKeyEnv: DEEPSEEK_API_KEY\n"
        f"    models:\n"
        f"      - id: {model_name}\n"
        f"        name: {model_name}\n"
        f"        contextWindow: 1000000\n"
        f"        maxTokens: 64000\n"
        f"        inputModalities:\n"
        f"          - text\n"
        f"          - image\n"
        f"- id: agent-default-model\n"
        f"  name: \"@deepseek-ai/dsh-agent-default-model\"\n"
        f"  config:\n"
        f"    provider: deepseek-official\n"
        f"    model: {model_name}\n"
    )
    try:
        with open(patch_file, "w", encoding="utf-8") as f:
            f.write(patch_content)
        return patch_file
    except Exception:
        logger.debug("动态生成 auto_dsh_patch.yml 失败", exc_info=True)
        return custom_patch


class DshClient:
    """DSH 任务调度与会话管理客户端。"""

    def __init__(self, db: Any = None) -> None:
        if db is None:
            try:
                from database_manager import DatabaseManager
                db = DatabaseManager()
            except Exception:
                db = None
        self.db = db
        self._dsh_bin = shutil.which("dsh")

    def is_available(self) -> bool:
        """检查当前环境是否支持运行 DSH 实例。"""
        if not Config.DSH_ENABLED:
            return False
        if not self._dsh_bin:
            return False
        return bool(_resolve_dsh_api_key())

    def _get_stored_session(self, session_key: str) -> str | None:
        if not self.db or not session_key:
            return None
        try:
            sid = self.db.get_state(f"dsh_session:{session_key}", "")
            return sid.strip() or None
        except Exception:
            return None

    def _save_session(self, session_key: str, session_id: str) -> None:
        if not self.db or not session_key or not session_id:
            return
        try:
            self.db.set_state(f"dsh_session:{session_key}", session_id.strip())
        except Exception:
            logger.debug("保存 DSH session_id 失败", exc_info=True)

    def run_task(
        self,
        task: str,
        session_key: str = "",
        timeout: int | None = None,
    ) -> str:
        """委派给 DSH 执行任务，返回最终文本结果。"""
        if not self.is_available():
            return "本地 DSH 超级大脑环境尚未配置就绪（未检测到可用的 dsh 运行时或 API 密钥）。"

        task = (task or "").strip()
        if not task:
            return "任务内容为空。"

        timeout = timeout or Config.DSH_TIMEOUT
        workspace = os.path.abspath(Config.DSH_WORKSPACE_DIR)
        os.makedirs(workspace, exist_ok=True)

        session_id = self._get_stored_session(session_key)

        # 确保自动生成或定位对齐的 DSH patch 配置
        patch_path = ensure_dsh_patch_file(workspace)

        api_key = _resolve_dsh_api_key()
        env = os.environ.copy()
        env["DEEPSEEK_API_KEY"] = api_key
        env["HOME"] = "/home/appuser"
        if patch_path and os.path.exists(patch_path):
            env["DSH_PATCH_PATH"] = patch_path

        cmd = [self._dsh_bin, "--profile", "headless", "--approval-policy", "never"]


        if session_id:
            # 已有 Session，继续多轮上下文
            cmd.extend(["--session-id", session_id, task])
            try:
                proc = subprocess.run(
                    cmd,
                    cwd=workspace,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                )
                if proc.returncode == 0:
                    out = proc.stdout.strip()
                    if out:
                        return out
                # 若旧 session 过期失效，清空记录并降级启动新 session
                logger.warning("DSH 恢复会话 %s 失败 (code=%s)，尝试创建新会话", session_id, proc.returncode)
                if self.db and session_key:
                    self.db.set_state(f"dsh_session:{session_key}", "")
            except subprocess.TimeoutExpired:
                return "任务执行时间过长，已在后台中止。"
            except Exception as e:
                logger.exception("执行 DSH 续写任务失败")
                return f"DSH 执行异常：{e}"

        # 首次执行或新会话：通过 --json 捕获生成的 session_id
        cmd_init = [
            self._dsh_bin,
            "--profile", "headless",
            "--approval-policy", "never",
            "--json",
            task,
        ]

        new_session_id = None
        final_answer: list[str] = []

        try:
            with subprocess.Popen(
                cmd_init,
                cwd=workspace,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            ) as proc:
                try:
                    stdout, stderr = proc.communicate(timeout=timeout)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    return "任务执行时间过长，已在后台中止。"

                for line in stdout.splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        data = json.loads(line)
                        msg_type = data.get("type")
                        if msg_type == "session":
                            new_session_id = data.get("sessionId")
                        elif msg_type == "text":
                            final_answer.append(data.get("text", ""))
                    except Exception:
                        pass

                if new_session_id and session_key:
                    self._save_session(session_key, new_session_id)

                reply = "".join(final_answer).strip()
                if reply:
                    return reply

                if proc.returncode != 0:
                    logger.warning("DSH 进程非零退出：%s, stderr: %s", proc.returncode, stderr[:200])
                    return "超级大脑执行遇到了一点问题，没有产出有效回答。"

                return "任务已执行完毕，但未产生文字输出。"

        except Exception as e:
            logger.exception("执行 DSH 初始化任务失败")
            return f"执行超级大脑任务失败：{e}"


class DshWebDaemon:
    """管理在后台常驻运行的 DSH 官方原生 Web UI 实例。"""

    def __init__(self, port: int = 3085) -> None:
        self.port = port
        self.proc: subprocess.Popen | None = None
        self.token: str | None = None
        self._lock = threading.Lock()
        self._started = False

    def start(self) -> None:
        """在后台线程中启动并保持 DSH Web 服务。"""
        with self._lock:
            if self._started:
                return
            self._started = True

        t = threading.Thread(target=self._run_loop, daemon=True, name="DshWebDaemon")
        t.start()

    def _get_local_ip(self) -> str:
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:
            return "127.0.0.1"

    def _run_loop(self) -> None:
        dsh_bin = shutil.which("dsh")
        if not dsh_bin or not Config.DSH_ENABLED:
            logger.info("DshWebDaemon 未启动：dsh 命令不可用或未启用")
            return

        api_key = _resolve_dsh_api_key()
        if not api_key:
            logger.info("DshWebDaemon 未启动：未检测到有效 API 密钥")
            return

        workspace = os.path.abspath(Config.DSH_WORKSPACE_DIR)
        os.makedirs(workspace, exist_ok=True)
        patch_path = ensure_dsh_patch_file(workspace)

        ip = self._get_local_ip()
        cmd = [
            dsh_bin, "--profile", "web",
            "--host", ip,
            "--port", str(self.port),
            "--no-open",
            "--trusted-host", "100.93.52.78",
            "--trusted-host", f"100.93.52.78:{self.port}",
            "--trusted-host", "localhost",
            "--trusted-host", f"localhost:{self.port}",
            "--trusted-host", ip,
            "--trusted-host", f"{ip}:{self.port}",
        ]

        env = os.environ.copy()
        env["DEEPSEEK_API_KEY"] = api_key
        if "HOME" not in env or env["HOME"] == "/":
            env["HOME"] = "/home/appuser"
        if patch_path and os.path.exists(patch_path):
            env["DSH_PATCH_PATH"] = patch_path

        # 过滤干扰代理
        for proxy_var in ("all_proxy", "ALL_PROXY", "http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY"):
            env.pop(proxy_var, None)

        logger.info("DshWebDaemon 正在启动 DSH Web 界面 (端口 %d)...", self.port)

        try:
            self.proc = subprocess.Popen(
                cmd,
                cwd=workspace,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )

            # 读取首屏输出，提取带 token 的登录 URL
            for line in self.proc.stdout:
                line_str = line.strip()
                if line_str:
                    logger.debug("dsh web out: %s", line_str)
                    m = re.search(r"token=([A-Za-z0-9_-]+)", line_str)
                    if m:
                        with self._lock:
                            self.token = m.group(1)
                        logger.info("DshWebDaemon 成功提取到 Web 认证令牌: %s", self.token[:8] + "...")

            self.proc.wait()
            logger.warning("DshWebDaemon 退出，返回码: %s", self.proc.returncode)
        except Exception:
            logger.exception("DshWebDaemon 运行发生异常")

    def get_token(self) -> str | None:
        with self._lock:
            return self.token


_web_daemon: DshWebDaemon | None = None


def get_dsh_web_daemon() -> DshWebDaemon:
    global _web_daemon
    if _web_daemon is None:
        _web_daemon = DshWebDaemon()
    return _web_daemon
