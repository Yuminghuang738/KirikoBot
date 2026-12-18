from __future__ import annotations

import os
from typing import Final

from dotenv import load_dotenv

load_dotenv()


def _service_key(explicit: str | None, *, url_configured: bool) -> str | None:
    """搜索/余额这类「DeepSeek 原生接口」的密钥回退。

    AI_API_KEY 只在地址被显式配置时才参与：它属于对话网关，拿它去打默认的
    DeepSeek 地址只会 401。地址是默认值时就只能靠专门的 key 或 DEEPSEEK_TOKEN。
    """
    return (
        explicit
        or os.getenv("DEEPSEEK_TOKEN")
        or (os.getenv("AI_API_KEY") if url_configured else None)
    )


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

    # AI 端点用厂商无关的名字：换一家 OpenAI 兼容网关只改 .env，代码不动。
    # 线上 .env 仍是 DEEPSEEK_* 四个旧名，所以新变量缺省时回落到旧名。
    AI_BASE_URL: Final[str] = (
        (os.getenv("AI_BASE_URL") or "").strip()
        or os.getenv("DEEPSEEK_API")
        or "https://api.deepseek.com/chat/completions"
    )
    AI_API_KEY: Final[str | None] = (
        (os.getenv("AI_API_KEY") or "").strip()
        or os.getenv("DEEPSEEK_TOKEN")
        or None
    )
    # ── Model ─────────────────────────────────────────
    # DeepSeek V4.1 Flash (API model name `deepseek-flash`). V4.1 Flash tops
    # the retired V4 Pro / V4 Flash / V4 Flash Vision Exp models and is
    # natively multimodal, so it is the single model used across the bot.
    # Override with DEEPSEEK_MODEL in .env without touching code.
    AI_MODEL: Final[str] = (
        (os.getenv("AI_MODEL") or "").strip()
        or os.getenv("DEEPSEEK_MODEL")
        or "deepseek-flash"
    )
    # 思考档位（low / high / max），只在「这一轮确实要思考」时下发。
    # 它是档位不是开关：关思考由 ai_capabilities.reasoning_off_value 表达
    # （DeepSeek 是 "none"），所以这个值只管主对话的档位，vision / judge /
    # profile / summary 一律显式关思考，与它无关。
    # 反过来：后端不认 reasoning_effort、或者没有可靠的关闭值时，客户端只能
    # 不下发该字段、落到服务端默认档——这一点只能靠能力位声明，配不动。
    AI_REASONING_EFFORT: Final[str] = (
        (os.getenv("AI_REASONING_EFFORT") or "").strip()
        or os.getenv("DEEPSEEK_REASONING_EFFORT")
        or "low"
    )
    # 通用 OpenAI 兼容档「关思考」要下发的 reasoning_effort 取值。
    # 留空 = 不声明（省略该字段，落到服务端默认档）——这是对未知网关最保守的行为。
    # 只在**你实测过这台网关认这个值**时才填：本项目的国内网关认 "none"
    # （实测 2.21s / reasoning_tokens=0），所以线上 .env 写 AI_REASONING_OFF_VALUE=none。
    # 别把某台机器的实测写进能力档：`OPENAI_COMPAT` 的语义是「任何非 DeepSeek 的
    # OpenAI 兼容网关」，发错值不会报错，只会静默按默认档跑（思考吃光 max_tokens）。
    AI_REASONING_OFF_VALUE: Final[str] = (
        os.getenv("AI_REASONING_OFF_VALUE") or ""
    ).strip()

    # ── 联网搜索 / 余额：DeepSeek 原生接口，地址只认自己 ──
    # 搜索和余额都不是 OpenAI 协议的一部分，换一家对话后端不代表人家也有
    # `/v1/tools/search` 和 `/user/balance`。所以地址**只认显式配置**，留空就用
    # 官方地址；`AI_BASE_URL` 和旧的 `DEEPSEEK_API` 都不参与——后者在迁移时通常
    # 已经被改成新网关的地址，跟着走会拼出不存在的路径（Gemini 实测 404）。
    SEARCH_API_URL: Final[str] = (os.getenv("SEARCH_API_URL") or "").strip()
    BALANCE_API_URL: Final[str] = (os.getenv("BALANCE_API_URL") or "").strip()
    BALANCE_DEFAULT_URL: Final[str] = "https://api.deepseek.com/user/balance"

    # 密钥规则：AI_API_KEY 是**网关**的钥匙，只有在地址被显式配置时才允许
    # 参与回退——否则会拿新网关的 key 去打 DeepSeek 的接口，得到 401。
    # 地址用默认值时，key 只能是 SEARCH/BALANCE_API_KEY 或 DEEPSEEK_TOKEN。
    SEARCH_API_KEY: Final[str | None] = _service_key(
        os.getenv("SEARCH_API_KEY"), url_configured=bool(SEARCH_API_URL)
    )
    BALANCE_API_KEY: Final[str | None] = _service_key(
        os.getenv("BALANCE_API_KEY"), url_configured=bool(BALANCE_API_URL)
    )

    @classmethod
    def search_configured(cls) -> bool:
        """联网搜索能不能用：只看搜索服务自己配没配密钥。

        **和 `AI_PROVIDER` 无关。** 搜索打的是 DeepSeek 的 `/v1/tools/search`，
        地址由 `SEARCH_API_URL` 决定、密钥由 `SEARCH_API_KEY` / `DEEPSEEK_TOKEN`
        决定，主对话跑在哪家后端后面都不影响它——这正是「主对话切 Gemini、
        搜索仍打 DeepSeek」这个组合成立的前提。

        工具的可见性挂在这里，不是挂 provider 的能力位：挂在能力位上，
        用户把主对话切到别家网关之后，配好的搜索会被一起藏起来。

        没 key 就没有可用结果（`web_search._search` 直接按 auth 失败返回），
        所以「配好」= 有 key；地址有官方默认值，不需要额外判断。
        """
        return bool(str(cls.SEARCH_API_KEY or "").strip())

    # ── 旧变量名（deprecated，只读别名）────────────────
    # 值永远等于上面四项。留着的唯一原因是仓库里还有调用方没迁完
    # （balance_service / web_search / dsh_client）；新代码一律用 AI_*。
    # 这样只设 AI_BASE_URL 时，老调用方也不会继续打旧地址。
    DEEPSEEK_API: Final[str] = AI_BASE_URL
    DEEPSEEK_TOKEN: Final[str | None] = AI_API_KEY
    DEEPSEEK_MODEL: Final[str] = AI_MODEL
    DEEPSEEK_REASONING_EFFORT: Final[str] = AI_REASONING_EFFORT

    # ── AI provider ───────────────────────────────────
    # 三个落点：deepseek（默认，OpenAI 兼容 HTTP）、antigravity（Google
    # Antigravity SDK，本地 localharness 子进程）、gemini（Google 的 OpenAI 兼容
    # 端点，只接主对话，后台仍走 AI_BASE_URL）。默认不切，便于灰度和一根开关
    # 回滚：AI_PROVIDER=deepseek 即可。
    AI_PROVIDER: Final[str] = (os.getenv("AI_PROVIDER") or "deepseek").strip().lower()
    # Antigravity SDK **只认** AI Studio 的 Gemini API key（api_key /
    # GEMINI_API_KEY / Vertex ADC）。实测不读 Antigravity IDE 的登录态，
    # 所以没有 key 时整条 antigravity 路径直接降级回 deepseek，不抛给业务。
    # 主对话切 Gemini 也用同一把 key（OpenAI 兼容端点就是 Bearer 鉴权）。
    GEMINI_API_KEY: Final[str] = (os.getenv("GEMINI_API_KEY") or "").strip()
    # 主对话第一跳。**每轮恰好一次**是硬约束：免费档只有 5 次/分钟，多一轮就是
    # 群聊直接卡死，所以这里没有重试、没有「再问一次补措辞」的循环。
    GEMINI_BASE_URL: Final[str] = (
        (os.getenv("GEMINI_BASE_URL") or "").strip()
        or "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    )
    GEMINI_MODEL: Final[str] = (
        os.getenv("GEMINI_MODEL") or "gemini-4-helium"
    ).strip()
    # 主对话是「要发给群里的字」：思考开、档位低（low 比 high 更像个在说话的人）。
    GEMINI_EFFORT: Final[str] = (
        os.getenv("GEMINI_EFFORT") or "low"
    ).strip().lower()
    # 出境代理，**只给 Google 生成式 API 用**（见 ai_proxy）。网关 / QQ / 网易云 /
    # 用户发来的图片 URL 一律直连，代码里不再读 HTTPS_PROXY。
    # 默认用 compose 服务名：容器重建换 IP 也不失效；自建环境设成空串即不用代理。
    AI_PROXY: Final[str] = (
        os.getenv("AI_PROXY", "http://proxy:7890") or ""
    ).strip()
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
    # SDK 导入失败后隔多久允许重试（秒）。导入结果原本被进程永久缓存，
    # 装好包也只能重启才好；60 秒是「不每条消息都试一次」和「装完一分钟
    # 内自愈」的折中。
    ANTIGRAVITY_SDK_RETRY: Final[float] = float(
        os.getenv("ANTIGRAVITY_SDK_RETRY") or "60"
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
    # 只记次数 / token / 延迟 / 成败，不算钱：单价只对 DeepSeek 有效，换成别家
    # provider 就是假数字，而 token 数留着，将来要算随时能算。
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
    # Uses DeepSeek's official vision model via the same API endpoint and
    # token as the chat model (DEEPSEEK_API / DEEPSEEK_TOKEN).
    # V4.1 Flash is natively multimodal, so it defaults to DEEPSEEK_MODEL.
    # Set VISION_ENABLED=0 to disable; image understanding then falls back
    # to context-based responses.
    VISION_ENABLED: Final[bool] = os.getenv("VISION_ENABLED", "1") == "1"
    VISION_MODEL: Final[str] = os.getenv("VISION_MODEL") or DEEPSEEK_MODEL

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
            # AI_API_KEY 是 AI_API_KEY → DEEPSEEK_TOKEN 的合并结果：两个名字
            # 配其中一个都算配好了，切换变量名时不会把服务卡在启动。
            "AI_API_KEY（或 DEEPSEEK_TOKEN）": cls.AI_API_KEY,
        }
        missing = [k for k, v in required.items() if not v]
        if missing:
            raise ValueError(
                f"Missing required environment variables: {', '.join(missing)}. "
                "Please check your .env file."
            )


Config.validate()
