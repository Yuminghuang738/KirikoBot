from __future__ import annotations

import os
from typing import Final

from dotenv import load_dotenv

load_dotenv()


class Config:
    ROBOT_QQ: Final[str | None] = os.getenv("ROBOT_QQ")
    ONEBOT_API: Final[str | None] = os.getenv("ONEBOT_API")
    # QQ accounts to exclude from profiling, affection, and data collection
    # (the bot itself + other known bots like QQ's built-in 小冰)
    BOT_QQ_LIST: Final[set[str]] = {
        qq for qq in [
            os.getenv("ROBOT_QQ"),
            os.getenv("EXTRA_BOT_QQ", "2854196306"),  # QQ 小冰
        ] if qq
    }
    ONEBOT_TOKEN: Final[str | None] = os.getenv("ONEBOT_TOKEN")
    # Shared secret LLBot signs its http-post events with. LLBot (OB11HttpPost)
    # sends `x-signature: sha1=<HMAC-SHA1(raw body)>` keyed by the token set on
    # its http-post connection — NOT an Authorization header. Defaults to
    # ONEBOT_TOKEN so a correctly configured deployment is protected with no
    # extra setting; set WEBHOOK_TOKEN to use a distinct secret.
    WEBHOOK_TOKEN: Final[str | None] = os.getenv("WEBHOOK_TOKEN") or os.getenv("ONEBOT_TOKEN")
    # ── Dashboard access ──────────────────────────────
    # The panel can delete data and drive the QQ account, so it is protected by
    # HTTP Basic auth. Leave DASHBOARD_PASSWORD empty and one is generated on
    # first start into KirikoBot/.dashboard_password (gitignored).
    DASHBOARD_USER: Final[str] = os.getenv("DASHBOARD_USER") or "admin"
    DASHBOARD_PASSWORD: Final[str | None] = os.getenv("DASHBOARD_PASSWORD")
    DASHBOARD_AUTH_ENABLED: Final[bool] = os.getenv("DASHBOARD_AUTH", "1") == "1"
    # 产物直链的对外基地址（如 https://bot.example.com）。留空时优先用请求的
    # Host 推导，再退回 http://localhost:5000；绝不写死内网 IP。
    PUBLIC_BASE_URL: Final[str] = (os.getenv("PUBLIC_BASE_URL") or "").strip()
    # 点歌音频给 llbot 拉取的基地址。llbot 和机器人在同一个 compose 网络里，
    # 用容器名直连（shared_files 同时挂到两个容器的 /app/shared_files）。
    MUSIC_AUDIO_BASE_URL: Final[str] = (
        os.getenv("MUSIC_AUDIO_BASE_URL") or "http://kirikobot:5000"
    ).rstrip("/")

    # ── AI 服务（OpenAI 兼容协议）─────────────────────
    # 业务层只认这三个变量，换供应商 = 改 .env，不动代码：
    #   AI_BASE_URL  完整的 chat/completions 地址（不是 API 根）
    #   AI_API_KEY   Bearer token
    #   AI_MODEL     模型名
    # 旧变量 DEEPSEEK_API / DEEPSEEK_TOKEN / DEEPSEEK_MODEL 继续生效：新变量
    # 缺省时回落到它们，线上 .env 还是旧的，不能一改就断。
    AI_BASE_URL: Final[str] = (
        os.getenv("AI_BASE_URL")
        or os.getenv("DEEPSEEK_API")
        or "https://api.deepseek.com/chat/completions"
    ).strip()
    AI_API_KEY: Final[str | None] = os.getenv("AI_API_KEY") or os.getenv("DEEPSEEK_TOKEN")
    # DeepSeek V4.1 Flash（API 模型名 `deepseek-flash`）原生多模态，全项目共用
    # 同一个模型；换供应商时改 AI_MODEL。
    AI_MODEL: Final[str] = (
        os.getenv("AI_MODEL") or os.getenv("DEEPSEEK_MODEL") or "deepseek-flash"
    ).strip()
    # 需要思考时下发的 reasoning_effort（OpenAI 官方参数）。DeepSeek 认
    # low / high / max，默认档是 `high`，看不见的推理 token 会主导延迟，
    # 所以主对话固定在 `low`：工具选择够用，回复时间大约减半。
    AI_REASONING_EFFORT: Final[str] = (
        os.getenv("AI_REASONING_EFFORT") or os.getenv("DEEPSEEK_REASONING_EFFORT") or "low"
    ).strip()
    # 不需要思考时（vision / judge / profile / memory）下发的档位。OpenAI 官方
    # 的「关」是 `none`；个别网关不认这个值，把它设成空字符串就完全不下发该
    # 字段，回落到供应商默认档 —— 这是换网关时唯一的逃生口。
    AI_REASONING_EFFORT_OFF: Final[str] = (
        os.getenv("AI_REASONING_EFFORT_OFF")
        if os.getenv("AI_REASONING_EFFORT_OFF") is not None
        else "none"
    ).strip()

    # ── 已弃用的旧变量名（兼容用，勿在新代码里引用）────────
    # 值就是上面那三个 AI_* 的同名值；业务层已全部改用 AI_*。
    DEEPSEEK_API: Final[str] = AI_BASE_URL
    DEEPSEEK_TOKEN: Final[str | None] = AI_API_KEY
    DEEPSEEK_MODEL: Final[str] = AI_MODEL
    DEEPSEEK_REASONING_EFFORT: Final[str] = AI_REASONING_EFFORT

    # ── Antigravity SDK provider（已停用，仅保留参考实现）────
    # ai_server 不再 import 它：agy 在阿里云成都连不上 Google、登录态在 D-Bus
    # keyring 里，能不能上生产待定。antigravity_provider.py 作为「单飞锁 +
    # 超时降级 + 熔断」的参考实现留着，它的 available() 现在恒为 False。
    AI_PROVIDER: Final[str] = (os.getenv("AI_PROVIDER") or "deepseek").strip().lower()
    # Antigravity SDK **只认** AI Studio 的 Gemini API key（api_key /
    # GEMINI_API_KEY / Vertex ADC）。实测不读 Antigravity IDE 的登录态，
    # 所以没有 key 时整条 antigravity 路径直接降级回 deepseek，不抛给业务。
    GEMINI_API_KEY: Final[str] = (os.getenv("GEMINI_API_KEY") or "").strip()
    ANTIGRAVITY_MODEL: Final[str] = os.getenv("ANTIGRAVITY_MODEL") or "gemini-4-hydrogen"
    # minimal / low / medium / high / xhigh；默认 medium，主对话不需要 xhigh
    ANTIGRAVITY_THINKING: Final[str] = (
        os.getenv("ANTIGRAVITY_THINKING") or "medium"
    ).strip().lower()
    # 单次 Agent 调用的墙钟上限（含所有工具轮次）。harness 起进程本身要几秒。
    ANTIGRAVITY_TIMEOUT: Final[int] = int(os.getenv("ANTIGRAVITY_TIMEOUT") or "150")
    # 主对话单轮预算：模型调用次数 / 工具调用次数上限，防止一个回合内失控。
    ANTIGRAVITY_MAX_MODEL_CALLS: Final[int] = int(
        os.getenv("ANTIGRAVITY_MAX_MODEL_CALLS") or "12"
    )
    ANTIGRAVITY_MAX_TOOL_CALLS: Final[int] = int(
        os.getenv("ANTIGRAVITY_MAX_TOOL_CALLS") or "8"
    )
    # quick_chat（judge / profile / memory 等后台任务）每小时调用上限。
    # 0 = 不限。超限直接返回 None，业务按现有「拿不到结果走默认值」处理。
    QUICK_CHAT_HOURLY_LIMIT: Final[int] = int(
        os.getenv("QUICK_CHAT_HOURLY_LIMIT") or "120"
    )
    # 等 harness 空闲的最长秒数；等不到就本次降级，避免线程永久堆积。
    ANTIGRAVITY_LOCK_WAIT: Final[int] = int(
        os.getenv("ANTIGRAVITY_LOCK_WAIT") or "30"
    )
    # OPTIONAL extra notes appended AFTER the built-in persona. Kiriko's
    # identity and delivery rules live in prompt_builder.PERSONA — that is the
    # single source of truth, and anything here is explicitly subordinate to it
    # (a contradictory line can no longer redefine her).
    GROUP_ROLE: Final[str | None] = os.getenv("GROUP_ROLE")
    PRIVATE_ROLE: Final[str | None] = os.getenv("PRIVATE_ROLE")
    TAROT_ROLE: Final[str | None] = os.getenv("TAROT_ROLE")

    REQUEST_TIMEOUT: Final[int] = 30
    MAX_RETRIES: Final[int] = 3

    # ── AI usage metrics ──────────────────────────────
    # Peak rates in USD per 1M tokens for deepseek-flash (off-peak is half).
    # Defaults match https://api-docs.deepseek.com/quick_start/pricing — prices
    # change, so override in .env rather than editing code.
    AI_PRICE_CACHE_HIT: Final[float] = float(os.getenv("AI_PRICE_CACHE_HIT") or 0.006)
    AI_PRICE_CACHE_MISS: Final[float] = float(os.getenv("AI_PRICE_CACHE_MISS") or 0.30)
    AI_PRICE_OUTPUT: Final[float] = float(os.getenv("AI_PRICE_OUTPUT") or 1.20)
    # Peak hours are 01:00-04:00 and 06:00-10:00 UTC, Mon-Fri.
    AI_METRICS_ENABLED: Final[bool] = os.getenv("AI_METRICS_ENABLED", "1") == "1"

    # ── Data retention & backups ──────────────────────    # Raw message tables grow forever otherwise. 0 disables pruning.
    # Aggregates (profiles, affection, tool counts) are never pruned.
    RETENTION_DAYS: Final[int] = int(os.getenv("RETENTION_DAYS") or 180)
    BACKUP_ENABLED: Final[bool] = os.getenv("BACKUP_ENABLED", "1") == "1"
    BACKUP_KEEP: Final[int] = int(os.getenv("BACKUP_KEEP") or 14)
    # Defaults inside the app directory: in Docker the app is /app and that is
    # the only path guaranteed to be writable *and* persisted by the compose
    # mount. Point BACKUP_DIR elsewhere only if you also mount it.
    BACKUP_DIR: Final[str] = os.getenv("BACKUP_DIR") or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "backups"
    )

    # ── LLBot WebUI bridge ────────────────────────────
    # The LLBot WebUI (React SPA) listens on :3080 and guards every /api/*
    # call with `x-webui-token: sha256(password)`. We proxy it same-origin so
    # the dashboard can show LLBot status/login/logs without a second login.
    # LLBOT_WEBUI_URL is how *this* process reaches it (Docker service name).
    LLBOT_WEBUI_URL: Final[str] = os.getenv("LLBOT_WEBUI_URL") or "http://llbot:3080"
    # How the *browser* reaches it, for the embedded WebQQ iframe. Empty means
    # "derive from the request host with port 3080".
    LLBOT_WEBUI_PUBLIC_URL: Final[str] = os.getenv("LLBOT_WEBUI_PUBLIC_URL") or ""
    # Explicit plaintext password; when unset we read the token file below.
    LLBOT_WEBUI_TOKEN: Final[str | None] = os.getenv("LLBOT_WEBUI_TOKEN")
    # Candidate locations of llbot_config/webui_token.txt (Docker mount first,
    # then paths relative to this file for running straight from the repo).
    LLBOT_TOKEN_PATHS: Final[tuple[str, ...]] = tuple(
        p for p in [
            os.getenv("LLBOT_TOKEN_FILE"),
            "/app/llbot_config/webui_token.txt",
            os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "llbot_config", "webui_token.txt"),
            os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "llbot_config", "webui_token.txt"),
        ] if p
    )

    # ── Vision (optional, for image description) ──────
    # 走同一套 OpenAI 兼容端点与密钥（AI_BASE_URL / AI_API_KEY）。
    # V4.1 Flash 原生多模态，默认沿用 AI_MODEL。
    # Set VISION_ENABLED=0 to disable; image understanding then falls back
    # to context-based responses.
    VISION_ENABLED: Final[bool] = os.getenv("VISION_ENABLED", "1") == "1"
    VISION_MODEL: Final[str] = os.getenv("VISION_MODEL") or AI_MODEL

    # ── Ambient group context (OFF by default) ────────
    # Reading the room is meant to be a *decision*: the model calls
    # `read_context` when it judges that it needs to. Attaching a transcript
    # to every message instead was tried and reverted — it made the bot's
    # awareness unconditional and blanketed, when what was actually wanted was
    # a looser trigger for the tool.
    #
    # What IS always on is quote awareness: if a message quotes something, the
    # quoted content is always resolved and attached (see _reply_note). That is
    # a fact about the current message, not a judgement call.
    #
    # Set GROUP_CONTEXT_ENABLED=1 to attach the transcript to every group
    # message as well. When on, it goes in the user message rather than the
    # system prompt so the large stable system prompt keeps hitting
    # DeepSeek's prefix cache.
    GROUP_CONTEXT_ENABLED: Final[bool] = os.getenv("GROUP_CONTEXT_ENABLED", "0") == "1"
    GROUP_CONTEXT_MINUTES: Final[int] = int(os.getenv("GROUP_CONTEXT_MINUTES") or 15)
    GROUP_CONTEXT_LIMIT: Final[int] = int(os.getenv("GROUP_CONTEXT_LIMIT") or 20)

    # How far back to count "how many times has this user pestered me" — the
    # signal behind the persona's escalating temper. Larger = slower to anger.
    PATIENCE_WINDOW_MINUTES: Final[int] = int(os.getenv("PATIENCE_WINDOW_MINUTES") or 10)
    # A temper that never subsides is worse than no temper at all, and one
    # that resets the instant the counting window rolls over isn't human
    # either. The mood decays to normal over this many minutes.
    MOOD_COOLDOWN_MINUTES: Final[int] = int(os.getenv("MOOD_COOLDOWN_MINUTES") or 30)

    # ── AI voice (QQ's own synthesis, via LLOneBot) ────
    # The model decides on its own whether to speak instead of type. Voice is
    # group-only (the LLOneBot endpoint is send_group_ai_record) and needs QQ's
    # AI voice feature to be available, so every failure falls back to text.
    VOICE_ENABLED: Final[bool] = os.getenv("VOICE_ENABLED", "1") == "1"
    # Kiriko is an 18-year-old tsundere girl, so this is the default timbre.
    # Verified present via get_ai_characters: lucy-voice-f38 = 傲娇少女.
    VOICE_DEFAULT_CHARACTER: Final[str] = os.getenv("VOICE_DEFAULT_CHARACTER") or "lucy-voice-f38"

    # ── DeepSeek Harness (DSH) 超级大脑扩展 ──────────────
    # 当遇到复杂编程、运行代码、深度分析或重度长任务时，作为 Agent 工具委派给本地 DSH 实例。
    DSH_ENABLED: Final[bool] = os.getenv("DSH_ENABLED", "1") == "1"
    # 默认 600 秒（10 分钟），确保复杂编程、深度代码运行与长程分析不被误超时掐断
    DSH_TIMEOUT: Final[int] = int(os.getenv("DSH_TIMEOUT") or 600)
    # DSH 思考强度（默认 low 快速挡），大幅降低无意义空转与响应延迟（可选 low/medium/high/off）
    DSH_REASONING_EFFORT: Final[str] = os.getenv("DSH_REASONING_EFFORT") or "low"
    DSH_PATCH_PATH: Final[str] = os.getenv("DSH_PATCH_PATH") or os.path.expanduser("~/.dsh/profiles/web/cordis.patch.yml")
    DSH_WORKSPACE_DIR: Final[str] = os.getenv("DSH_WORKSPACE_DIR") or "/tmp/kiriko_dsh_workspace"
    # 同时在跑的 DSH 任务上限；满了立刻回「排队」而不是占住聊天线程等 600 秒。
    DSH_MAX_CONCURRENCY: Final[int] = int(os.getenv("DSH_MAX_CONCURRENCY") or 2)

    # ── 分层记忆（conversation_summaries）───────────────
    # 紧急总开关：改它需要 force-recreate 容器；日常灰度走
    # feature_settings.memory_layers（默认关，面板/DB 即时生效）。
    MEMORY_LAYERS_ENABLED: Final[bool] = os.getenv("MEMORY_LAYERS_ENABLED", "1") == "1"
    MEMORY_RAW_MESSAGES: Final[int] = int(os.getenv("MEMORY_RAW_MESSAGES") or 24)
    MEMORY_RAW_MAX_CHARS: Final[int] = int(os.getenv("MEMORY_RAW_MAX_CHARS") or 3000)
    MEMORY_SUMMARY_MAX_CHARS: Final[int] = int(os.getenv("MEMORY_SUMMARY_MAX_CHARS") or 500)
    MEMORY_SUMMARY_FACTS: Final[int] = int(os.getenv("MEMORY_SUMMARY_FACTS") or 2)
    MEMORY_SUMMARY_KEEP: Final[int] = int(os.getenv("MEMORY_SUMMARY_KEEP") or 6)
    MEMORY_SUMMARY_RETRY_TURNS: Final[int] = int(os.getenv("MEMORY_SUMMARY_RETRY_TURNS") or 3)

    @classmethod
    def validate(cls) -> None:
        required: dict[str, str | None] = {
            "ROBOT_QQ": cls.ROBOT_QQ,
            "ONEBOT_API": cls.ONEBOT_API,
            "ONEBOT_TOKEN": cls.ONEBOT_TOKEN,
            "AI_API_KEY": cls.AI_API_KEY,
        }
        missing = [k for k, v in required.items() if not v]
        if missing:
            hint = ""
            if "AI_API_KEY" in missing:
                hint = " (AI_API_KEY 也可以用旧变量名 DEEPSEEK_TOKEN)"
            raise ValueError(
                f"Missing required environment variables: {', '.join(missing)}. "
                f"Please check your .env file.{hint}"
            )


Config.validate()
