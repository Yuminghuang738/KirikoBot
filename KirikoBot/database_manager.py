from __future__ import annotations

import difflib
import logging
import re
import sqlite3
import threading
import time
from datetime import datetime
from typing import Any

logger = logging.getLogger(__name__)

VALID_TABLES = {
    "history", "tarot_history", "tarot_content",
    "group_messages", "user_profiles", "tool_usage",
    "reminders", "group_rate_limits", "profile_memories",
    "stickers",
    "user_affection", "user_affection_log",
    "feature_settings", "bot_messages", "ai_calls", "profile_history",
    "app_state", "user_mood",
}


def _thread_title(messages: list[dict[str, Any]]) -> str:
    """A short label for a thread — first non-empty member line."""
    for m in messages:
        text = (m.get("content") or "").strip()
        if text and not m.get("is_bot"):
            return text[:24] + ("…" if len(text) > 24 else "")
    return "(机器人发言)"


class DatabaseManager:
    def __init__(self, db_file: str = "robot.db") -> None:
        self.db_file = db_file
        self._member_cache: dict[str, list[dict[str, str]]] = {}
        # One connection per thread. Previously every call opened a new
        # sqlite3 connection and — because `with conn:` only commits, it does
        # not close — leaked it until GC. The app runs a 16-thread WSGI pool
        # plus a 12-thread worker pool, so those added up.
        self._local = threading.local()
        self._create_table()

    def get_connect(self) -> sqlite3.Connection:
        """Thread-local connection. Use as a context manager:

            with db.get_connect() as conn:   # commits / rolls back on exit
                ...
        """
        conn = getattr(self._local, "conn", None)
        if conn is None:
            try:
                conn = sqlite3.connect(self.db_file, timeout=15)
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                self._local.conn = conn
            except sqlite3.Error:
                logger.exception("Failed to connect to database %s", self.db_file)
                raise
        return conn

    def close(self) -> None:
        """Close this thread's connection (call on shutdown / in tests)."""
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            finally:
                self._local.conn = None

    @staticmethod
    def _migrate_user_profiles(connect: sqlite3.Connection) -> None:
        """把画像收敛成「单一用户单一画像」。

        这里有一段来回改的历史，值得写下来：

        最早的 schema 是 `user_id TEXT NOT NULL UNIQUE` + 一个 group_id 列。问题
        是同一个用户在多个群活动时，画像会被**反复覆盖**——他在 A 群说的话算出来
        的画像，一在 B 群说话就被 B 群的覆盖掉，于是 get_group_profiles() 在 A 群
        就查不到他了。

        当时的修法是改成复合键 `(user_id, group_id)`，确实解决了「画像丢失」，
        但制造了更糟的问题：**同一个人变成了好几份互不相干的画像**，每个群一份，
        私聊还单独一份 —— 结果「你了解我多少」取决于你在哪儿问他。画像的初衷是
        全方位了解一个人，多群聊和私聊的消息本来就该汇总成一份。

        这个迁移把每个用户的分散画像合并：**取消息数最多的那份**（它背后的样本
        最多、描述最有依据），消息数按所有群**求和**（这样重新分析的节奏判断不会
        失真），落选的那几份写进 profile_history 留档而不是直接丢掉 —— 它们会随
        统一后的消息历史在下次分析时被重新生成。
        """
        cols = [r[1] for r in connect.execute("PRAGMA table_info(user_profiles)")]
        if "group_id" not in cols:
            return  # 已经是单画像结构

        logger.info("Migrating user_profiles → 单一用户单一画像 (UNIQUE(user_id))")

        connect.execute("ALTER TABLE user_profiles RENAME TO user_profiles_old")
        connect.execute("DROP INDEX IF EXISTS idx_up_user")

        # 落选的画像先留档，别让别的群的观察白丢。
        # 注意顺序：必须在 RENAME **之后** —— 这里引用的就是 user_profiles_old。
        try:
            connect.execute(
                """INSERT INTO profile_history
                       (user_id, group_id, profile_json, message_count)
                   SELECT o.user_id, o.group_id, o.profile_json, o.message_count
                     FROM user_profiles_old o
                    WHERE o.id NOT IN (
                          SELECT id FROM user_profiles_old o2
                           WHERE o2.user_id = o.user_id
                           ORDER BY message_count DESC, last_updated DESC LIMIT 1)"""
            )
        except sqlite3.Error:
            logger.debug("落选画像留档失败，继续迁移", exc_info=True)

        connect.execute(
            """CREATE TABLE user_profiles(
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id       TEXT NOT NULL UNIQUE,
                user_name     TEXT NOT NULL,
                profile_json  TEXT NOT NULL DEFAULT '{}',
                message_count INTEGER DEFAULT 0,
                last_updated  DATETIME DEFAULT (datetime('now', 'localtime'))
            )"""
        )
        connect.execute(
            """INSERT OR IGNORE INTO user_profiles
                   (user_id, user_name, profile_json, message_count, last_updated)
               SELECT o.user_id,
                      o.user_name,
                      o.profile_json,
                      (SELECT SUM(message_count) FROM user_profiles_old
                        WHERE user_id = o.user_id),
                      (SELECT MAX(last_updated) FROM user_profiles_old
                        WHERE user_id = o.user_id)
                 FROM user_profiles_old o
                WHERE o.id = (SELECT id FROM user_profiles_old
                               WHERE user_id = o.user_id
                               ORDER BY message_count DESC, last_updated DESC
                               LIMIT 1)"""
        )
        connect.execute("DROP TABLE user_profiles_old")
        logger.info("user_profiles migration done")

    def _create_table(self) -> None:
        try:
            with self.get_connect() as connect:
                connect.execute(
                    """CREATE TABLE IF NOT EXISTS history(
                        id           INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id      TEXT NOT NULL,
                        group_id     TEXT,
                        role         TEXT NOT NULL,
                        content      TEXT NOT NULL,
                        tool_calls   TEXT,
                        tool_call_id TEXT,
                        timestamp DATETIME DEFAULT (datetime('now', 'localtime'))
                    )"""
                )
                # Migration: keep the turn's thinking chain so a user can ask
                # "what were you thinking" about the PREVIOUS reply.
                try:
                    connect.execute("ALTER TABLE history ADD COLUMN reasoning TEXT DEFAULT ''")
                except sqlite3.OperationalError:
                    pass  # Column already exists
                # 每条回复实际用的是哪个模型 / 哪家 provider。explain_self 会显示
                # 它，回落时用户能一眼看出「为什么今天变笨了」。老数据留空。
                for col in ("provider", "model"):
                    try:
                        connect.execute(
                            f"ALTER TABLE history ADD COLUMN {col} TEXT DEFAULT ''")
                    except sqlite3.OperationalError:
                        pass  # Column already exists
                connect.execute(
                    """CREATE TABLE IF NOT EXISTS tarot_history(
                        id        INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id   TEXT NOT NULL,
                        card_name TEXT NOT NULL,
                        timestamp DATETIME DEFAULT (datetime('now', 'localtime'))
                    )"""
                )
                connect.execute(
                    """CREATE TABLE IF NOT EXISTS tarot_content(
                        id        INTEGER PRIMARY KEY AUTOINCREMENT,
                        card_name TEXT NOT NULL,
                        card_text TEXT NOT NULL,
                        card_path TEXT NOT NULL
                    )"""
                )
                connect.execute(
                    """CREATE TABLE IF NOT EXISTS app_state(
                        key   TEXT PRIMARY KEY,
                        value TEXT DEFAULT ''
                    )"""
                )
                connect.execute(
                    """CREATE TABLE IF NOT EXISTS user_mood(
                        user_id    TEXT NOT NULL,
                        group_id   TEXT NOT NULL DEFAULT '',
                        level      INTEGER DEFAULT 0,
                        updated_at DATETIME DEFAULT (datetime('now','localtime')),
                        PRIMARY KEY (user_id, group_id)
                    )"""
                )
                connect.execute(
                    """CREATE TABLE IF NOT EXISTS group_messages(
                        id         INTEGER PRIMARY KEY AUTOINCREMENT,
                        group_id   TEXT NOT NULL,
                        user_id    TEXT NOT NULL,
                        user_name  TEXT NOT NULL,
                        user_role  TEXT DEFAULT '',
                        content    TEXT NOT NULL,
                        msg_type   TEXT DEFAULT 'text',
                        timestamp  DATETIME DEFAULT (datetime('now', 'localtime'))
                    )"""
                )
                # Migration: message id + quote linkage. Enables quote-aware
                # context ("user B is replying to what you said") and recall.
                # message_seq is the QQ seq that a reply segment references;
                # message_id is LLBot's short id used by delete_msg/get_msg.
                # ts_exact is a sub-second epoch stamp: `timestamp` only has
                # second resolution, which is too coarse to interleave a bot
                # reply with the member message it answers.
                for col, col_type in [
                    ("message_id", "INTEGER"),
                    ("message_seq", "INTEGER"),
                    ("reply_to_seq", "INTEGER"),
                    ("ts_exact", "REAL"),
                ]:
                    try:
                        connect.execute(
                            f"ALTER TABLE group_messages ADD COLUMN {col} {col_type}"
                        )
                    except sqlite3.OperationalError:
                        pass  # Column already exists
                connect.execute(
                    """CREATE TABLE IF NOT EXISTS profile_history(
                        id           INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id      TEXT NOT NULL,
                        group_id     TEXT NOT NULL,
                        profile_json TEXT NOT NULL,
                        message_count INTEGER DEFAULT 0,
                        recorded_at  DATETIME DEFAULT (datetime('now', 'localtime'))
                    )"""
                )
                connect.execute(
                    """CREATE TABLE IF NOT EXISTS group_rate_limits(
                        group_id         TEXT PRIMARY KEY,
                        user_enabled     INTEGER NOT NULL DEFAULT 0,
                        user_window_min  INTEGER NOT NULL DEFAULT 10,
                        user_max         INTEGER NOT NULL DEFAULT 20,
                        group_enabled    INTEGER NOT NULL DEFAULT 0,
                        group_window_min INTEGER NOT NULL DEFAULT 10,
                        group_max        INTEGER NOT NULL DEFAULT 30,
                        updated_at       DATETIME DEFAULT (datetime('now', 'localtime'))
                    )"""
                )
                connect.execute(
                    """CREATE TABLE IF NOT EXISTS ai_calls(
                        id                INTEGER PRIMARY KEY AUTOINCREMENT,
                        timestamp         DATETIME DEFAULT (datetime('now', 'localtime')),
                        source            TEXT DEFAULT '',
                        kind              TEXT DEFAULT 'chat',
                        model             TEXT DEFAULT '',
                        provider          TEXT DEFAULT '',
                        group_id          TEXT DEFAULT '',
                        prompt_tokens     INTEGER DEFAULT 0,
                        completion_tokens INTEGER DEFAULT 0,
                        reasoning_tokens  INTEGER DEFAULT 0,
                        cache_hit_tokens  INTEGER DEFAULT 0,
                        cache_miss_tokens INTEGER DEFAULT 0,
                        latency_ms        INTEGER DEFAULT 0,
                        success           INTEGER DEFAULT 1,
                        error             TEXT DEFAULT '',
                        utc_hour          INTEGER,
                        utc_weekday       INTEGER
                    )"""
                )
                # 老库补列：调用层换 provider 后要区分 deepseek / antigravity。
                # 只加列不删，回滚代码后旧数据仍可读。
                try:
                    connect.execute(
                        "ALTER TABLE ai_calls ADD COLUMN provider TEXT DEFAULT ''"
                    )
                except sqlite3.OperationalError:
                    pass  # 列已存在
                connect.execute(
                    "CREATE INDEX IF NOT EXISTS idx_ai_ts ON ai_calls(timestamp)"
                )
                connect.execute(
                    """CREATE TABLE IF NOT EXISTS bot_messages(
                        id         INTEGER PRIMARY KEY AUTOINCREMENT,
                        group_id   TEXT NOT NULL,
                        target_user_id TEXT DEFAULT '',
                        message_id INTEGER,
                        text       TEXT DEFAULT '',
                        recalled   INTEGER DEFAULT 0,
                        ts_exact   REAL,
                        created_at DATETIME DEFAULT (datetime('now', 'localtime'))
                    )"""
                )
                # Older databases predate the addressee column.
                bot_cols = {r[1] for r in connect.execute("PRAGMA table_info(bot_messages)")}
                if "target_user_id" not in bot_cols:
                    connect.execute(
                        "ALTER TABLE bot_messages ADD COLUMN target_user_id TEXT DEFAULT ''"
                    )
                connect.execute(
                    """CREATE TABLE IF NOT EXISTS user_profiles(
                        id           INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id      TEXT NOT NULL UNIQUE,
                        user_name    TEXT NOT NULL,
                        profile_json TEXT NOT NULL DEFAULT '{}',
                        message_count INTEGER DEFAULT 0,
                        last_updated DATETIME DEFAULT (datetime('now', 'localtime'))
                    )"""
                )
                self._migrate_user_profiles(connect)
                connect.execute(
                    """CREATE TABLE IF NOT EXISTS reminders(
                        id          INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id     TEXT NOT NULL,
                        group_id    TEXT,
                        user_name   TEXT NOT NULL,
                        content     TEXT NOT NULL,
                        remind_time TEXT NOT NULL,
                        fired       INTEGER DEFAULT 0,
                        created_at  DATETIME DEFAULT (datetime('now', 'localtime'))
                    )"""
                )
                # Migration: add repeat_daily column for daily recurring reminders
                try:
                    connect.execute(
                        "ALTER TABLE reminders ADD COLUMN repeat_daily INTEGER DEFAULT 0"
                    )
                except sqlite3.OperationalError:
                    pass  # Column already exists
                connect.execute(
                    """CREATE TABLE IF NOT EXISTS tool_usage(
                        id         INTEGER PRIMARY KEY AUTOINCREMENT,
                        tool_name  TEXT NOT NULL,
                        user_id    TEXT NOT NULL,
                        group_id   TEXT,
                        timestamp  DATETIME DEFAULT (datetime('now', 'localtime'))
                    )"""
                )
                # Migration: keep enough of each invocation to replay the chain
                # ("which tool with what args, and what came back"), so the bot
                # can explain what it just did when asked.
                for col, col_type in [
                    ("arguments", "TEXT DEFAULT ''"),
                    ("result", "TEXT DEFAULT ''"),
                    ("reasoning", "TEXT DEFAULT ''"),
                    # 阶段 7：DSH 任务的可观测字段（只加列）
                    ("duration_ms", "INTEGER DEFAULT 0"),
                    ("status", "TEXT DEFAULT ''"),
                    ("session_key", "TEXT DEFAULT ''"),
                    ("session_recovered", "INTEGER DEFAULT -1"),
                    ("queue_wait_ms", "INTEGER DEFAULT 0"),
                    ("error", "TEXT DEFAULT ''"),
                ]:
                    try:
                        connect.execute(f"ALTER TABLE tool_usage ADD COLUMN {col} {col_type}")
                    except sqlite3.OperationalError:
                        pass  # Column already exists
                connect.execute(
                    """CREATE TABLE IF NOT EXISTS stickers(
                        id              INTEGER PRIMARY KEY AUTOINCREMENT,
                        filename        TEXT NOT NULL UNIQUE,
                        file_hash       TEXT NOT NULL,
                        category        TEXT DEFAULT '未分类',
                        content_desc    TEXT DEFAULT '',
                        emotion         TEXT DEFAULT '',
                        file_size       INTEGER DEFAULT 0,
                        source_group_id TEXT,
                        source_user_id  TEXT,
                        categorized_at  DATETIME,
                        collected_at    DATETIME DEFAULT (datetime('now', 'localtime'))
                    )"""
                )
                # 对话历史按 (用户, 群) 取最近几条，记忆门控也按用户计数：没有这个索引时
                # 每条群消息都会全表 COUNT(*)，数据一大就慢。
                connect.execute(
                    "CREATE INDEX IF NOT EXISTS idx_history_user_group "
                    "ON history(user_id, group_id, id)"
                )
                connect.execute(
                    """CREATE TABLE IF NOT EXISTS user_affection(
                        id                INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id           TEXT NOT NULL,
                        group_id          TEXT NOT NULL,
                        scope             TEXT DEFAULT 'group',
                        user_name         TEXT NOT NULL,
                        affection_score   REAL DEFAULT 50.0,
                        interaction_count INTEGER DEFAULT 0,
                        positive_count    INTEGER DEFAULT 0,
                        negative_count    INTEGER DEFAULT 0,
                        last_interaction  DATETIME,
                        relationship      TEXT DEFAULT 'neutral',
                        notes             TEXT DEFAULT '',
                        streak_days       INTEGER DEFAULT 0,
                        last_seen_date    TEXT DEFAULT '',
                        created_at        DATETIME DEFAULT (datetime('now', 'localtime')),
                        updated_at        DATETIME DEFAULT (datetime('now', 'localtime')),
                        UNIQUE(user_id, group_id)
                    )"""
                )
                connect.execute(
                    """CREATE TABLE IF NOT EXISTS user_affection_log(
                        id         INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id    TEXT NOT NULL,
                        group_id   TEXT NOT NULL,
                        scope      TEXT DEFAULT 'group',
                        date       TEXT NOT NULL,
                        delta      REAL DEFAULT 0,
                        event      TEXT DEFAULT 'misc',
                        timestamp  DATETIME DEFAULT (datetime('now', 'localtime'))
                    )"""
                )
                # 老库补列（新建的表已经有这些列了，ALTER 会报错，忽略即可）
                for stmt in (
                    "ALTER TABLE user_affection ADD COLUMN streak_days INTEGER DEFAULT 0",
                    "ALTER TABLE user_affection ADD COLUMN last_seen_date TEXT DEFAULT ''",
                    "ALTER TABLE user_affection_log ADD COLUMN event TEXT DEFAULT 'misc'",
                    # 阶段 6：群/私聊分量。旧行默认 group，私聊分量用 group_id=''，
                    # 重复执行安全；不 backfill、不建汇总表。
                    "ALTER TABLE user_affection ADD COLUMN scope TEXT DEFAULT 'group'",
                    "ALTER TABLE user_affection_log ADD COLUMN scope TEXT DEFAULT 'group'",
                ):
                    try:
                        connect.execute(stmt)
                    except sqlite3.OperationalError:
                        pass  # Column already exists
                connect.execute(
                    """CREATE TABLE IF NOT EXISTS profile_memories(
                        id           INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id      TEXT NOT NULL,
                        content      TEXT NOT NULL,
                        kind         TEXT DEFAULT 'event',
                        created_at   DATETIME DEFAULT (datetime('now', 'localtime')),
                        last_used_at DATETIME,
                        used_count   INTEGER DEFAULT 0
                    )"""
                )
                connect.execute(
                    "CREATE INDEX IF NOT EXISTS idx_pm_user ON profile_memories(user_id)"
                )
                # Per-group / per-user feature toggles. settings_json only stores
                # DISABLED keys; missing key or missing row = enabled.
                # ── 已废弃功能的表：直接删掉（幂等）──
                # 群订阅推送、版本管理都整体移除了，留着表只会让代码看起来还有功能
                # 自学习已移除：笔记表与其分界线一并删掉（运行时已不再读写）
                for dead in ("group_subscriptions", "app_versions", "changelog", "amp_heads", "learning_log"):
                    connect.execute(f"DROP TABLE IF EXISTS {dead}")
                # 箱头爬取的进度状态也清掉，免得面板/日志里冒出孤立键
                try:
                    connect.execute(
                        "DELETE FROM app_state WHERE key IN "
                        "('amp_crawl_last', 'amp_crawl_running', 'learning_rubric_cutoff_id')"
                    )
                except sqlite3.OperationalError:
                    pass  # app_state 可能还没建
                connect.execute(
                    """CREATE TABLE IF NOT EXISTS feature_settings(
                        scope_type    TEXT NOT NULL,
                        scope_id      TEXT NOT NULL,
                        settings_json TEXT NOT NULL DEFAULT '{}',
                        updated_at    DATETIME DEFAULT (datetime('now', 'localtime')),
                        PRIMARY KEY (scope_type, scope_id)
                    )"""
                )
                # 分层记忆摘要：只加表，不改 history 结构。高水位由
                # MAX(to_history_id) 推导；UNIQUE 用非空的 scope_id，避免
                # SQLite「NULL != NULL」让私聊摘要重复。
                connect.execute(
                    """CREATE TABLE IF NOT EXISTS conversation_summaries(
                        id              INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id         TEXT NOT NULL,
                        scope_id        TEXT NOT NULL,
                        group_id        TEXT,
                        from_history_id INTEGER NOT NULL,
                        to_history_id   INTEGER NOT NULL,
                        summary         TEXT NOT NULL,
                        facts_json      TEXT NOT NULL DEFAULT '[]',
                        msg_count       INTEGER NOT NULL DEFAULT 0,
                        model           TEXT NOT NULL DEFAULT '',
                        created_at      DATETIME DEFAULT (datetime('now', 'localtime')),
                        UNIQUE(user_id, scope_id, to_history_id)
                    )"""
                )
                connect.execute(
                    "CREATE INDEX IF NOT EXISTS idx_cs_scope "
                    "ON conversation_summaries(user_id, scope_id, id)"
                )
                # Index for fast lookups
                connect.execute(
                    "CREATE INDEX IF NOT EXISTS idx_gm_user ON group_messages(user_id, group_id)"
                )
                connect.execute(
                    "CREATE INDEX IF NOT EXISTS idx_up_user ON user_profiles(user_id)"
                )
                connect.execute(
                    "CREATE INDEX IF NOT EXISTS idx_ua_user ON user_affection(user_id, group_id)"
                )
                connect.execute(
                    "CREATE INDEX IF NOT EXISTS idx_ual_user ON user_affection_log(user_id, group_id, date)"
                )
        except sqlite3.Error:
            logger.exception("Failed to create database tables")
            raise

    def fetch_data(self, sql: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        try:
            with self.get_connect() as connect:
                cursor = connect.execute(sql, params)
                return cursor.fetchall()
        except sqlite3.Error:
            logger.exception("Database query failed: %s", sql)
            raise

    def execute_action(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        try:
            with self.get_connect() as connect:
                connect.execute(sql, params)
        except sqlite3.Error:
            logger.exception("Database write failed: %s", sql)
            raise

    def _validate_table(self, table: str) -> None:
        if table not in VALID_TABLES:
            raise ValueError(f"Invalid table name: {table}")

    def takeout(
        self, table: str, column: str,
        table_format: str | None = None, params: tuple[Any, ...] = (),
    ) -> list[tuple[Any, ...]]:
        self._validate_table(table)
        if table_format:
            sql = f"SELECT {column} FROM {table} WHERE {table_format} ORDER BY ID DESC LIMIT 12"
        else:
            sql = f"SELECT {column} FROM {table} ORDER BY ID DESC LIMIT 12"
        return self.fetch_data(sql, params)

    def deposit(
        self, table: str, column: str,
        table_format: str, params: tuple[Any, ...],
    ) -> None:
        self._validate_table(table)
        sql = f"INSERT INTO {table} {column} VALUES {table_format}"
        self.execute_action(sql, params)

    # ── Chat history ───────────────────────────────────

    def deposit_chat_history(
        self, role: str, user_id: str, group_id: str | None,
        content: str, tool_calls: str, tool_call_id: str,
        reasoning: str = "",
        provider: str = "", model: str = "",
    ) -> None:
        self.deposit(
            "history",
            "(role, user_id, group_id, content, tool_calls, tool_call_id, "
            "reasoning, provider, model)",
            "(?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (role, user_id, group_id, content, tool_calls, tool_call_id,
             reasoning[:8000], (provider or "")[:40], (model or "")[:80]),
        )

    def get_last_bot_turn(self, user_id: str, group_id: str | None) -> dict[str, Any] | None:
        """The bot's most recent finished reply, with its thinking chain.

        Used by explain_self: when the user asks about "the previous message",
        the current turn has not been saved yet, so the newest assistant row
        *is* the previous reply.
        """
        try:
            rows = self.fetch_data(
                "SELECT content, tool_calls, reasoning, timestamp, provider, model "
                "FROM history "
                "WHERE role = 'assistant' AND user_id = ? AND IFNULL(group_id,'') = ? "
                "ORDER BY id DESC LIMIT 1",
                (user_id, group_id or ""),
            )
        except sqlite3.Error:
            logger.exception("last bot turn query failed")
            return None
        if not rows:
            return None
        return {"content": rows[0][0], "tool_calls": rows[0][1] or "",
                "reasoning": rows[0][2] or "", "timestamp": rows[0][3],
                "provider": rows[0][4] or "", "model": rows[0][5] or ""}

    def deposit_tarot_history(self, user_id: str, card_name: str) -> None:
        self.deposit("tarot_history", "(user_id, card_name)", "(?, ?)", (user_id, card_name))

    # 上下文取数上限（原始行）。通用 takeout() 写死了 LIMIT 12，而 tool 行也占名额，
    # 实际只能拿到 4 轮。这里专用一条 SQL：只取 user/assistant，取 40 行，足够装满 24 条消息。
    CHAT_HISTORY_RAW_LIMIT = 40

    def takeout_chat_history(self, user_id: str, group_id: str | None,
                             limit: int | None = None) -> list[tuple[Any, ...]]:
        scope = "group_id = ?" if group_id else "group_id IS NULL"
        params: tuple[Any, ...] = (user_id, group_id) if group_id else (user_id,)
        rows = self.fetch_data(
            "SELECT role, content, tool_calls, tool_call_id, timestamp FROM history "
            f"WHERE user_id = ? AND {scope} AND role IN ('user', 'assistant') "
            "ORDER BY id DESC LIMIT ?",
            (*params, int(limit or self.CHAT_HISTORY_RAW_LIMIT)),
        )
        rows.reverse()                       # 调用方拿到的是从旧到新
        return rows

    # ── 分层记忆：conversation_summaries ────────────────
    # 只加表、只读写新表；旧表/旧列一概不动，回滚 = MEMORY_LAYERS_ENABLED=0。

    @staticmethod
    def memory_scope_clause(scope_id: str) -> tuple[str, tuple[Any, ...]]:
        """私聊 scope 用 group_id IS NULL，群用 group_id = ?。"""
        if str(scope_id) == "private":
            return ("group_id IS NULL", ())
        return ("group_id = ?", (str(scope_id),))

    def get_summary_high_water(self, user_id: str, scope_id: str) -> int:
        rows = self.fetch_data(
            "SELECT COALESCE(MAX(to_history_id), 0) FROM conversation_summaries "
            "WHERE user_id = ? AND scope_id = ?",
            (user_id, str(scope_id)),
        )
        return int(rows[0][0] or 0) if rows else 0

    def get_latest_summary(self, user_id: str, scope_id: str) -> dict[str, Any] | None:
        rows = self.fetch_data(
            "SELECT id, from_history_id, to_history_id, summary, facts_json, msg_count "
            "FROM conversation_summaries WHERE user_id = ? AND scope_id = ? "
            "ORDER BY id DESC LIMIT 1",
            (user_id, str(scope_id)),
        )
        if not rows:
            return None
        return {
            "id": rows[0][0],
            "from_history_id": rows[0][1],
            "to_history_id": rows[0][2],
            "summary": rows[0][3] or "",
            "facts_json": rows[0][4] or "[]",
            "msg_count": rows[0][5] or 0,
        }

    def save_summary(self, user_id: str, scope_id: str, group_id: str | None,
                     from_history_id: int, to_history_id: int, summary: str,
                     facts_json: str = "[]", msg_count: int = 0,
                     model: str = "") -> bool:
        """写入一行摘要；UNIQUE 冲突时返回 False（另一 worker 已写）。"""
        try:
            with self.get_connect() as conn:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO conversation_summaries"
                    "(user_id, scope_id, group_id, from_history_id, to_history_id, "
                    " summary, facts_json, msg_count, model) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (user_id, str(scope_id), group_id, int(from_history_id),
                     int(to_history_id), summary, facts_json, int(msg_count), model),
                )
                return cur.rowcount == 1
        except sqlite3.Error:
            logger.exception("save_summary failed for %s/%s", user_id, scope_id)
            return False

    def get_latest_summary_any_scope(self, user_id: str) -> dict[str, Any] | None:
        """该用户任意 scope 的最新摘要（画像提取时拼在最近对话前）。"""
        rows = self.fetch_data(
            "SELECT id, scope_id, from_history_id, to_history_id, summary, facts_json, msg_count "
            "FROM conversation_summaries WHERE user_id = ? ORDER BY id DESC LIMIT 1",
            (user_id,),
        )
        if not rows:
            return None
        return {
            "id": rows[0][0], "scope_id": rows[0][1],
            "from_history_id": rows[0][2], "to_history_id": rows[0][3],
            "summary": rows[0][4] or "", "facts_json": rows[0][5] or "[]",
            "msg_count": rows[0][6] or 0,
        }

    def list_recent_summaries(self, user_id: str, scope_id: str,
                              limit: int = 6) -> list[dict[str, Any]]:
        rows = self.fetch_data(
            "SELECT id, from_history_id, to_history_id, summary, facts_json, msg_count "
            "FROM conversation_summaries WHERE user_id = ? AND scope_id = ? "
            "ORDER BY id DESC LIMIT ?",
            (user_id, str(scope_id), int(limit)),
        )
        return [
            {"id": r[0], "from_history_id": r[1], "to_history_id": r[2],
             "summary": r[3] or "", "facts_json": r[4] or "[]", "msg_count": r[5] or 0}
            for r in rows
        ]

    def fetch_history_window(self, user_id: str, scope_id: str,
                             limit: int) -> list[dict[str, Any]]:
        """按时间正序返回最近 limit 条（含 id），供记忆层判断缺口。"""
        where, params = self.memory_scope_clause(scope_id)
        rows = self.fetch_data(
            "SELECT id, role, content, tool_calls, tool_call_id, timestamp FROM history "
            f"WHERE user_id = ? AND {where} AND role IN ('user', 'assistant') "
            "ORDER BY id DESC LIMIT ?",
            (user_id, *params, int(limit)),
        )
        rows.reverse()
        return [
            {"id": r[0], "role": r[1], "content": r[2] or "",
             "tool_calls": r[3] or "", "tool_call_id": r[4] or "",
             "timestamp": r[5] or ""}
            for r in rows
        ]

    def fetch_pending_history(self, user_id: str, scope_id: str,
                              after_id: int, limit: int = 48) -> list[dict[str, Any]]:
        """id > after_id 且尚未被摘要的消息，按时间正序。"""
        where, params = self.memory_scope_clause(scope_id)
        rows = self.fetch_data(
            "SELECT id, role, content, tool_calls, tool_call_id FROM history "
            f"WHERE user_id = ? AND {where} AND id > ? AND role IN ('user', 'assistant') "
            "ORDER BY id ASC LIMIT ?",
            (user_id, *params, int(after_id), int(limit)),
        )
        return [
            {"id": r[0], "role": r[1], "content": r[2] or "",
             "tool_calls": r[3] or "", "tool_call_id": r[4] or ""}
            for r in rows
        ]

    def prune_conversation_summaries(self, cutoff: str | None = None,
                                     keep: int | None = None) -> int:
        """按时间清理 + 每个 scope 只保留最近 keep 行。返回删除行数。"""
        removed = 0
        if cutoff:
            rows = self.fetch_data(
                "SELECT COUNT(*) FROM conversation_summaries WHERE created_at < ?",
                (cutoff,),
            )
            removed += int(rows[0][0] or 0) if rows else 0
            self.execute_action(
                "DELETE FROM conversation_summaries WHERE created_at < ?", (cutoff,),
            )
        if keep:
            scopes = self.fetch_data(
                "SELECT DISTINCT user_id, scope_id FROM conversation_summaries"
            )
            for uid, sid in scopes:
                old = self.fetch_data(
                    "SELECT id FROM conversation_summaries WHERE user_id = ? AND scope_id = ? "
                    "ORDER BY id DESC LIMIT -1 OFFSET ?",
                    (uid, sid, int(keep)),
                )
                for (rid,) in old:
                    self.execute_action("DELETE FROM conversation_summaries WHERE id = ?", (rid,))
                    removed += 1
        return removed

    def takeout_tarot_history(self, user_id: str) -> list[tuple[Any, ...]]:
        return self.takeout("tarot_history", "card_name, timestamp", "user_id = ?", (user_id,))

    # ── Group message recording ────────────────────────

    def record_group_message(
        self, group_id: str, user_id: str, user_name: str,
        content: str, user_role: str = "", msg_type: str = "text",
        message_id: int | None = None, message_seq: int | None = None,
        reply_to_seq: int | None = None,
    ) -> None:
        self.deposit(
            "group_messages",
            "(group_id, user_id, user_name, user_role, content, msg_type, "
            "message_id, message_seq, reply_to_seq, ts_exact)",
            "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (group_id, user_id, user_name, user_role, content, msg_type,
             message_id, message_seq, reply_to_seq, time.time()),
        )

    def get_user_messages(
        self, user_id: str, limit: int = 50,
    ) -> list[tuple[Any, ...]]:
        """这个用户说过的话 —— **跨所有群 + 私聊**。

        画像是全局一份，所以取样也必须跨群；私聊消息只存在历史表
        （``history.role='user'``，group_id 为 NULL），以前漏了它，导致占
        85% 对话量的私聊完全不进画像。两表按 (content, 分钟) 去重，避免在群里
        对 bot 说的话被算两次。
        """
        try:
            rows = self.fetch_data(
                "SELECT content, timestamp FROM group_messages WHERE user_id = ? "
                "UNION ALL "
                "SELECT content, timestamp FROM history "
                "WHERE user_id = ? AND role = 'user'",
                (user_id, user_id),
            )
        except sqlite3.Error:
            logger.exception("get_user_messages failed for %s", user_id)
            return []
        seen: set[tuple[str, str]] = set()
        merged: list[tuple[Any, ...]] = []
        for content, timestamp in rows:
            text = (content or "").strip()
            if not text:
                continue
            key = (text, str(timestamp or "")[:16])
            if key in seen:
                continue
            seen.add(key)
            merged.append((content, timestamp))
        merged.sort(key=lambda r: str(r[1] or ""), reverse=True)
        return merged[:limit]

    def count_user_messages(self, user_id: str) -> int:
        """这个用户一共说过多少话（跨所有群 + 私聊，按内容+分钟去重）。"""
        rows = self.fetch_data(
            "SELECT COUNT(*) FROM ("
            "  SELECT DISTINCT content, substr(timestamp, 1, 16) FROM ("
            "    SELECT content, timestamp FROM group_messages WHERE user_id = ? "
            "    UNION ALL "
            "    SELECT content, timestamp FROM history "
            "    WHERE user_id = ? AND role = 'user'"
            "  ) WHERE content IS NOT NULL AND content <> ''"
            ")",
            (user_id, user_id),
        )
        return rows[0][0] if rows else 0

    def get_recent_group_messages(
        self, group_id: str, limit: int = 100,
    ) -> list[tuple[Any, ...]]:
        if group_id:
            return self.fetch_data(
                "SELECT user_id, user_name, content, timestamp FROM group_messages "
                "WHERE group_id = ? ORDER BY id DESC LIMIT ?",
                (group_id, limit),
            )
        return self.fetch_data(
            "SELECT user_id, user_name, content, timestamp FROM group_messages "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        )

    # ── Bot's own messages (recall + "is this mine?") ────

    # Sort key used to interleave two tables by real time. `timestamp` is only
    # second-precision, so ts_exact (epoch float) is preferred, falling back to
    # a converted julianday for rows written before the column existed.
    _MEMBER_SORT = "IFNULL(ts_exact, (julianday(timestamp) - 2440587.5) * 86400.0)"
    _BOT_SORT = "IFNULL(ts_exact, (julianday(created_at) - 2440587.5) * 86400.0)"

    def record_bot_message(self, group_id: str, message_id: int | None,
                           text: str = "", target_user_id: str = "") -> None:
        """Record one of our own messages, and who it was addressed to.

        `target_user_id` is the person being replied to (from the outgoing
        `at` segment). Without it there is no way to tell "B quoting what I
        said to A" from "A quoting what I said to A", and the bot treats the
        new speaker as the old one.
        """
        if message_id is None:
            return
        self.execute_action(
            "INSERT INTO bot_messages (group_id, message_id, text, ts_exact, target_user_id) "
            "VALUES (?, ?, ?, ?, ?)",
            (group_id, message_id, text[:500], time.time(), str(target_user_id or "")),
        )

    def get_last_bot_message(self, group_id: str, max_age_seconds: int = 110) -> dict[str, Any] | None:
        """Most recent message the bot sent to this group, within the recall window.

        QQ lets a normal member recall their own message for roughly two
        minutes; older ids are useless, so they are filtered out here rather
        than failing at the API.
        """
        try:
            rows = self.fetch_data(
                "SELECT message_id, text, created_at FROM bot_messages "
                "WHERE group_id = ? AND recalled = 0 AND message_id IS NOT NULL "
                "AND created_at >= datetime('now', 'localtime', ?) "
                "ORDER BY id DESC LIMIT 1",
                (group_id, f"-{int(max_age_seconds)} seconds"),
            )
        except sqlite3.Error:
            logger.exception("get_last_bot_message failed")
            return None
        if not rows:
            return None
        return {"message_id": rows[0][0], "text": rows[0][1], "created_at": rows[0][2]}

    def mark_bot_message_recalled(self, message_id: int) -> None:
        self.execute_action(
            "UPDATE bot_messages SET recalled = 1 WHERE message_id = ?", (message_id,)
        )

    # ── Group activity analysis ──────────────────────────

    def get_daily_group_stats(self, group_id: str, day: str | None = None) -> dict[str, Any]:
        """One day of activity for a group: totals, top speakers, hourly spread.

        `day` is YYYY-MM-DD; defaults to today. Note `timestamp` is the time the
        event was stored (localtime), which is what "today" means to the group.
        """
        day = day or datetime.now().strftime("%Y-%m-%d")

        def scalar(sql: str, params: tuple = ()) -> int:
            try:
                return self.fetch_data(sql, params)[0][0] or 0
            except (sqlite3.Error, IndexError, TypeError):
                logger.exception("daily stats query failed")
                return 0

        base = "FROM group_messages WHERE group_id = ? AND date(timestamp) = ?"
        args = (group_id, day)

        try:
            top_rows = self.fetch_data(
                f"SELECT user_name, COUNT(*) c, user_id {base} GROUP BY user_id "
                "ORDER BY c DESC LIMIT 10", args,
            )
        except sqlite3.Error:
            logger.exception("daily stats top-speaker query failed")
            top_rows = []

        hourly = [0] * 24
        try:
            for hour, count in self.fetch_data(
                f"SELECT CAST(strftime('%H', timestamp) AS INTEGER), COUNT(*) {base} "
                "GROUP BY 1", args,
            ):
                if isinstance(hour, int) and 0 <= hour < 24:
                    hourly[hour] = count
        except sqlite3.Error:
            logger.exception("daily stats hourly query failed")

        return {
            "date": day,
            "total": scalar(f"SELECT COUNT(*) {base}", args),
            "active_users": scalar(f"SELECT COUNT(DISTINCT user_id) {base}", args),
            "images": scalar(f"SELECT COUNT(*) {base} AND content = '[图片消息]'", args),
            "top": [{"user_name": r[0], "count": r[1], "user_id": r[2]} for r in top_rows],
            "hourly": hourly,
        }

    # Label used for the bot's own lines when merging transcripts. The bot's
    # outgoing messages live in `bot_messages` (they are not echoed back by
    # LLBot unless reportSelfMessage is on), so both tables are unioned.
    BOT_DISPLAY_NAME = "Kiriko"

    @staticmethod
    def _clamp_int(value: Any, default: int, lo: int, hi: int) -> int:
        """Coerce a caller-supplied number into range.

        `value or default` would be wrong here: 0 is a legitimate (if useless)
        input, and the model may also hand us a string.
        """
        try:
            n = int(value)
        except (TypeError, ValueError):
            n = default
        return max(lo, min(n, hi))

    # Patience ladder. Counts come from `history`, not `group_messages`:
    # history only holds messages the bot actually processed (i.e. addressed to
    # it), so a user chatting with other people does not count as pestering it.
    # The escalation is tsundere, not anger: the bot gets more sulky and
    # eventually slacks off, but never turns genuinely mean.
    PESTER_LEVELS = (
        (0, "正常"),
        (2, "有点小情绪"),
        (4, "开始傲娇"),
        (6, "傲娇加倍"),
        (9, "摆烂不干了"),
    )
    _REPEAT_RATIO = 0.8   # how similar a message must be to count as "the same"

    def get_recent_pestering(self, user_id: str, group_id: str | None,
                             minutes: int = 10, text: str = "") -> dict[str, Any]:
        """How hard this user has been leaning on the bot lately.

        Progressive emotion needs a *memory of how many times* it has been
        asked, and each request is otherwise independent — the model cannot
        count what it cannot see. So the count and the repeat count are
        computed here and handed to the model as a fact.

        Returns {"count", "repeats", "level", "label"}. `count` excludes the
        message being answered (it is not saved yet).
        """
        minutes = self._clamp_int(minutes, 10, 1, 24 * 60)
        try:
            rows = self.fetch_data(
                "SELECT content FROM history "
                "WHERE role = 'user' AND user_id = ? AND IFNULL(group_id,'') = ? "
                "AND timestamp >= datetime('now','localtime',?) "
                "ORDER BY id DESC LIMIT 20",
                (user_id, group_id or "", f"-{minutes} minutes"),
            )
        except Exception:
            # Best-effort: a mood signal that fails must not make the bot angry,
            # nor break the reply it was only decorating.
            logger.debug("pestering query failed", exc_info=True)
            return {"count": 0, "repeats": 0, "level": 0, "label": "正常"}

        past = [str(r[0] or "") for r in rows]
        count = len(past)

        needle = self._squeeze(text)
        repeats = 0
        if needle:
            for old in past:
                old_n = self._squeeze(old)
                if old_n and difflib.SequenceMatcher(None, needle, old_n).ratio() >= self._REPEAT_RATIO:
                    repeats += 1

        level = 0
        for idx, (threshold, _label) in enumerate(self.PESTER_LEVELS):
            if count >= threshold:
                level = idx
        # Repeats are the stronger signal: asking the same thing again is more
        # annoying than merely talking a lot.
        level = max(level, min(repeats, len(self.PESTER_LEVELS) - 1))
        return {"count": count, "repeats": repeats, "level": level,
                "label": self.PESTER_LEVELS[level][1]}

    @staticmethod
    def _squeeze(text: str) -> str:
        """Lowercase, punctuation-free — so "在吗？" and "在吗" are the same."""
        return re.sub(r"[\s\W_]+", "", (text or "").lower())

    # ── Mood with a cooldown ──────────────────────────────
    MAX_MOOD_LEVEL = 4

    def _read_mood(self, user_id: str, group_id: str | None) -> tuple[int, str]:
        try:
            rows = self.fetch_data(
                "SELECT level, updated_at FROM user_mood "
                "WHERE user_id = ? AND group_id = ?", (user_id, group_id or ""))
        except Exception:
            return 0, ""
        if not rows:
            return 0, ""
        return int(rows[0][0] or 0), str(rows[0][1] or "")

    def _write_mood(self, user_id: str, group_id: str | None, level: int) -> None:
        try:
            if level <= 0:
                self.execute_action(
                    "DELETE FROM user_mood WHERE user_id = ? AND group_id = ?",
                    (user_id, group_id or ""))
                return
            self.execute_action(
                "INSERT INTO user_mood (user_id, group_id, level, updated_at) "
                "VALUES (?, ?, ?, datetime('now','localtime')) "
                "ON CONFLICT(user_id, group_id) DO UPDATE SET "
                "level = excluded.level, updated_at = excluded.updated_at",
                (user_id, group_id or "", level))
        except Exception:
            logger.debug("mood write failed", exc_info=True)

    def get_today_tarot(self, user_id: str) -> dict[str, Any] | None:
        """The card this user already drew today, with its text and image.

        One card per person per day: drawing again would make the reading
        meaningless ("the cards said X, now they say Y"), so a repeat shows
        the *original* card rather than a fresh one — good or bad, it stands.
        """
        try:
            rows = self.fetch_data(
                "SELECT card_name, timestamp FROM tarot_history "
                "WHERE user_id = ? AND date(timestamp) = date('now','localtime') "
                "ORDER BY id DESC LIMIT 1",
                (user_id,),
            )
        except Exception:
            # Best-effort by design: if this fails we fall through to drawing a
            # card. That is the wrong side of the daily limit to err on, but
            # refusing every reading because of a transient DB error is worse.
            logger.exception("today's tarot query failed")
            return None
        if not rows:
            return None

        name = str(rows[0][0] or "").strip()
        card = {"card_name": name, "timestamp": rows[0][1],
                "card_text": "", "card_path": ""}
        try:
            detail = self.fetch_data(
                "SELECT card_text, card_path FROM tarot_content "
                "WHERE TRIM(card_name) = ? LIMIT 1", (name,))
        except sqlite3.Error:
            logger.debug("tarot card lookup failed", exc_info=True)
            detail = []
        if detail:
            card["card_text"] = detail[0][0] or ""
            card["card_path"] = detail[0][1] or ""
        return card

    def get_mood(self, user_id: str, group_id: str | None, text: str = "",
                 pressure_minutes: int = 10, cooldown_minutes: int = 30) -> dict[str, Any]:
        """The bot's current temper toward this user, and how it is cooling.

        Mood has to be *state*, not just a property of the last few messages.
        Otherwise someone who has just been driven up the wall is instantly
        pleasant again the moment the counting window rolls over, which is not
        how a person works — and a temper that never subsides is worse.

        So the stored level decays linearly to zero over `cooldown_minutes`,
        and the current message's pressure sets a floor. Both directions are
        modelled: quick to rise, slow-ish to forgive.
        """
        pressure = self.get_recent_pestering(
            user_id, group_id, minutes=pressure_minutes, text=text)

        stored, updated = self._read_mood(user_id, group_id)
        cooldown = max(1, int(cooldown_minutes or 30))
        decayed = 0
        cooling = False
        if stored > 0 and updated:
            try:
                elapsed = (datetime.now() - datetime.strptime(
                    updated, "%Y-%m-%d %H:%M:%S")).total_seconds() / 60.0
            except ValueError:
                elapsed = 0.0
            # Decay in whole steps. Truncating the remaining level instead
            # would shave a level off the moment a second had passed, so a
            # freshly-earned 4 read back as a 3.
            step = cooldown / float(self.MAX_MOOD_LEVEL)
            steps = int(elapsed // step)
            decayed = max(0, min(stored, stored - steps))
            cooling = decayed < stored

        level = max(decayed, int(pressure["level"]))
        level = max(0, min(level, self.MAX_MOOD_LEVEL))
        self._write_mood(user_id, group_id, level)

        return {
            "level": level,
            "label": self.PESTER_LEVELS[level][1],
            "cooling": cooling and level > 0,
            "count": pressure["count"],
            "repeats": pressure["repeats"],
        }

    def find_quoted(self, group_id: str | None, message_id: Any) -> dict[str, Any] | None:
        """Resolve a quoted message id to its text and author.

        This exists because LLBot's `reply` segment carries **only the id** —
        `{"type": "reply", "data": {"id": "75563830"}}`, with no text, no
        sender and no segments. The earlier code assumed the quoted content
        arrived inline in the event, so every quote note came out empty and
        quoting the bot — the exact case that motivates the feature — did
        nothing at all. Our own tables already hold everything: `bot_messages`
        for the bot's own lines, `group_messages` for everyone else's.
        """
        try:
            mid = int(message_id)
        except (TypeError, ValueError):
            return None

        # The bot's lines first: telling "they are quoting ME" apart from
        # "they are quoting someone else" is the whole point of the feature.
        #
        # Group-scoped first, then a global fallback. Scoping alone fails
        # *silently* whenever the group id does not match byte-for-byte, and a
        # dropped quote note is invisible — the bot just answers as if nothing
        # had been quoted. QQ message ids are unique account-wide, so the
        # fallback is safe and turns a silent miss into a hit.
        lookups = (
            ("SELECT text, target_user_id FROM bot_messages WHERE message_id = ?"
             " AND group_id = ? ORDER BY id DESC LIMIT 1", True, True),
            ("SELECT text, target_user_id FROM bot_messages WHERE message_id = ?"
             " ORDER BY id DESC LIMIT 1", True, False),
            ("SELECT content, user_name FROM group_messages WHERE message_id = ?"
             " AND group_id = ? ORDER BY id DESC LIMIT 1", False, True),
            ("SELECT content, user_name FROM group_messages WHERE message_id = ?"
             " ORDER BY id DESC LIMIT 1", False, False),
        )
        for sql, own, scoped in lookups:
            if scoped and group_id is None:
                continue
            params = (mid, group_id) if scoped else (mid,)
            try:
                rows = self.fetch_data(sql, params)
            except sqlite3.Error:
                logger.debug("find_quoted lookup failed", exc_info=True)
                continue
            if not rows:
                continue
            if own:
                target_id = str(rows[0][1] or "") if len(rows[0]) > 1 else ""
                return {"text": rows[0][0] or "", "user_name": "", "is_own": True,
                        "target_name": self._resolve_user_name(group_id, target_id)}
            return {"text": rows[0][0] or "", "user_name": rows[0][1] or "",
                    "is_own": False, "target_name": ""}
        return None

    def fetch_quoted_target(self, group_id: str | None, message_id: Any) -> str:
        """Raw addressee id recorded for one of our own messages (debug/tests)."""
        try:
            mid = int(message_id)
        except (TypeError, ValueError):
            return ""
        try:
            rows = self.fetch_data(
                "SELECT target_user_id FROM bot_messages WHERE message_id = ? "
                "AND (? IS NULL OR group_id = ?) ORDER BY id DESC LIMIT 1",
                (mid, group_id, group_id))
        except Exception:
            return ""
        return str(rows[0][0] or "") if rows else ""

    def _resolve_user_name(self, group_id: str | None, user_id: str) -> str:
        """Best-effort display name for a QQ number, from what we have seen."""
        if not user_id:
            return ""
        try:
            rows = self.fetch_data(
                "SELECT user_name FROM group_messages WHERE user_id = ? "
                "AND (? IS NULL OR group_id = ?) ORDER BY id DESC LIMIT 1",
                (user_id, group_id, group_id))
        except Exception:
            logger.debug("user name lookup failed", exc_info=True)
            return ""
        return str(rows[0][0] or "") if rows else ""

    def get_recent_group_context(
        self, group_id: str, minutes: int = 30, limit: int = 40,
        exclude_user: str | None = None, exclude_message_id: Any = None,
    ) -> list[dict[str, Any]]:
        """Recent group transcript, oldest-first, for the AI's context tool.

        Includes the bot's own lines so the model can see what it already said
        and who was answering whom.

        `exclude_message_id` drops just the message being answered. Prefer it
        over `exclude_user`: the current message is already recorded in
        `group_messages` by the time this runs, but dropping the whole author
        also hides everything *else* they said — and messages that never
        mentioned the bot appear in no other context at all, so "那这个呢"
        would have nothing to point at.
        """
        minutes = self._clamp_int(minutes, 30, 1, 24 * 60)
        limit = self._clamp_int(limit, 40, 1, 200)
        since = f"-{minutes} minutes"

        member_sql = (
            "SELECT user_name, content, timestamp, 0 AS is_bot, "
            f"       {self._MEMBER_SORT} AS sort_key "
            "FROM group_messages "
            "WHERE group_id = ? AND timestamp >= datetime('now','localtime',?)"
        )
        params: list[Any] = [group_id, since]
        if exclude_user:
            member_sql += " AND user_id != ?"
            params.append(exclude_user)
        if exclude_message_id is not None:
            member_sql += " AND (message_id IS NULL OR message_id != ?)"
            params.append(exclude_message_id)

        # Placeholders are positional, in the order they appear in the SQL.
        params.append(self.BOT_DISPLAY_NAME)
        params.extend([group_id, since])
        if exclude_message_id is not None:
            # bot_messages keeps its own id space, but applying the same
            # filter costs nothing and keeps the two branches symmetric.
            bot_id_filter = " AND (message_id IS NULL OR message_id != ?)"
            params.append(exclude_message_id)
        else:
            bot_id_filter = ""

        sql = (
            f"{member_sql} UNION ALL "
            "SELECT ?, text, created_at, 1 AS is_bot, "
            f"       {self._BOT_SORT} AS sort_key "
            "FROM bot_messages "
            "WHERE group_id = ? AND recalled = 0 "
            "AND created_at >= datetime('now','localtime',?)"
            f"{bot_id_filter} "
            "ORDER BY sort_key DESC LIMIT ?"
        )
        params.append(limit)

        try:
            rows = self.fetch_data(sql, tuple(params))
        except sqlite3.Error:
            logger.exception("recent context query failed")
            return []
        return [
            {"user_name": r[0], "content": r[1], "timestamp": r[2], "is_bot": bool(r[3])}
            for r in reversed(rows)
        ]

    def get_group_message_page(
        self, group_id: str, day: str | None = None, keyword: str = "",
        user_name: str = "", page: int = 1, size: int = 100,
    ) -> dict[str, Any]:
        """Paginated group transcript for the dashboard review page.

        Members' messages and the bot's own lines are unioned so the review
        shows the conversation as it actually happened.
        """
        page = self._clamp_int(page, 1, 1, 10_000)
        size = self._clamp_int(size, 100, 1, 500)

        member_where = ["group_id = ?"]
        bot_where = ["group_id = ?"]
        member_params: list[Any] = [group_id]
        bot_params: list[Any] = [group_id]

        if day:
            member_where.append("date(timestamp) = ?")
            member_params.append(day)
            bot_where.append("date(created_at) = ?")
            bot_params.append(day)
        if keyword:
            member_where.append("content LIKE ?")
            member_params.append(f"%{keyword}%")
            bot_where.append("text LIKE ?")
            bot_params.append(f"%{keyword}%")
        if user_name:
            member_where.append("user_name = ?")
            member_params.append(user_name)
            # Bot rows carry no real sender, so they only match the bot label.
            bot_where.append("? = ?")
            bot_params.extend([user_name, self.BOT_DISPLAY_NAME])

        # sort_key keeps messages that share a timestamp in insertion order —
        # a plain ORDER BY timestamp is unstable for back-to-back messages.
        union = (
            "SELECT user_name, content, timestamp, message_seq, reply_to_seq, 0 AS is_bot, "
            f"       {self._MEMBER_SORT} AS sort_key "
            f"FROM group_messages WHERE {' AND '.join(member_where)} "
            "UNION ALL "
            "SELECT ?, text, created_at, NULL, NULL, 1 AS is_bot, "
            f"       {self._BOT_SORT} AS sort_key "
            f"FROM bot_messages WHERE {' AND '.join(bot_where)}"
        )
        # member placeholders come first, then the bot SELECT's label, then bot's own
        params = member_params + [self.BOT_DISPLAY_NAME] + bot_params

        try:
            total = self.fetch_data(
                f"SELECT COUNT(*) FROM ({union})", tuple(params)
            )[0][0]
            rows = self.fetch_data(
                "SELECT user_name, content, timestamp, message_seq, reply_to_seq, is_bot "
                f"FROM ({union}) ORDER BY sort_key DESC LIMIT ? OFFSET ?",
                tuple(params) + (size, (page - 1) * size),
            )
        except (sqlite3.Error, IndexError, TypeError):
            logger.exception("group message page query failed")
            return {"items": [], "total": 0, "page": page, "pages": 0}

        items = [
            {"user_name": r[0], "content": r[1], "timestamp": r[2],
             "message_seq": r[3], "reply_to_seq": r[4], "is_bot": bool(r[5])}
            for r in reversed(rows)   # oldest-first within the page
        ]
        return {
            "items": items,
            "total": total,
            "page": page,
            "pages": max(1, (total + size - 1) // size),
        }

    def get_group_days(self, group_id: str, limit: int = 60) -> list[dict[str, Any]]:
        """Days that have messages, newest first (for the review page picker)."""
        try:
            rows = self.fetch_data(
                "SELECT date(timestamp) d, COUNT(*) FROM group_messages "
                "WHERE group_id = ? GROUP BY d ORDER BY d DESC LIMIT ?",
                (group_id, limit),
            )
        except sqlite3.Error:
            return []
        return [{"date": r[0], "count": r[1]} for r in rows if r[0]]

    # ── Group push subscriptions ─────────────────────────



    _RATE_DEFAULTS: dict[str, int] = {
        "user_enabled": 0,      "user_window_min": 10, "user_max": 20,
        "group_enabled": 0,     "group_window_min": 10, "group_max": 30,
    }
    _RATE_COLS = ("user_enabled", "user_window_min", "user_max",
                  "group_enabled", "group_window_min", "group_max")

    def get_rate_limit(self, group_id: str) -> dict[str, Any]:
        """这个群的限流配置。没配过就返回空 dict，调用方补默认值。"""
        try:
            rows = self.fetch_data(
                "SELECT user_enabled, user_window_min, user_max, "
                "       group_enabled, group_window_min, group_max "
                "  FROM group_rate_limits WHERE group_id = ?",
                (group_id,),
            )
        except sqlite3.Error:
            logger.exception("rate limit query failed")
            return {}
        if not rows:
            return {}
        out = dict(zip(self._RATE_COLS, rows[0]))
        out["user_enabled"] = bool(out["user_enabled"])
        out["group_enabled"] = bool(out["group_enabled"])
        return out

    def set_rate_limit(self, group_id: str, **fields: Any) -> dict[str, Any]:
        """写入/更新一个群的限流配置。没给的字段保持原值。"""
        current = dict(self._RATE_DEFAULTS)
        for k, v in (self.get_rate_limit(group_id) or {}).items():
            current[k] = int(bool(v)) if k.endswith("_enabled") else int(v)

        for key in self._RATE_DEFAULTS:
            if key not in fields or fields[key] is None:
                continue
            value = fields[key]
            if key.endswith("_enabled"):
                current[key] = 1 if value else 0
            else:
                hi = 1440 if "window" in key else 1000
                current[key] = self._clamp_int(int(value), self._RATE_DEFAULTS[key], 1, hi)

        self.execute_action(
            "INSERT INTO group_rate_limits "
            "  (group_id, user_enabled, user_window_min, user_max, "
            "   group_enabled, group_window_min, group_max, updated_at) "
            "VALUES (?,?,?,?,?,?,?, datetime('now','localtime')) "
            "ON CONFLICT(group_id) DO UPDATE SET "
            "  user_enabled=excluded.user_enabled, user_window_min=excluded.user_window_min, "
            "  user_max=excluded.user_max, group_enabled=excluded.group_enabled, "
            "  group_window_min=excluded.group_window_min, group_max=excluded.group_max, "
            "  updated_at=excluded.updated_at",
            (str(group_id), current["user_enabled"], current["user_window_min"], current["user_max"],
             current["group_enabled"], current["group_window_min"], current["group_max"]),
        )
        return self.get_rate_limit(group_id)

    def all_rate_limits(self) -> list[dict[str, Any]]:
        """所有配过的群（面板用）。"""
        rows = self.fetch_data(
            "SELECT group_id, user_enabled, user_window_min, user_max, "
            "       group_enabled, group_window_min, group_max, updated_at "
            "  FROM group_rate_limits ORDER BY group_id"
        )
        out: list[dict[str, Any]] = []
        for r in rows:
            out.append({
                "group_id": r[0],
                "user_enabled": bool(r[1]), "user_window_min": r[2], "user_max": r[3],
                "group_enabled": bool(r[4]), "group_window_min": r[5], "group_max": r[6],
                "updated_at": r[7],
            })
        return out



    def get_profile_history(self, user_id: str, limit: int = 3) -> list[dict[str, Any]]:
        """Earlier profile snapshots, newest first.

        画像是全局一份，所以历史也按 user_id 取 —— 不再按群过滤（group_id 列
        保留只是为了记录那条快照是从哪个群来的）。
        """
        limit = self._clamp_int(limit, 3, 1, 10)
        try:
            rows = self.fetch_data(
                "SELECT profile_json, message_count, recorded_at FROM profile_history "
                "WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                (user_id, limit),
            )
        except sqlite3.Error:
            return []
        import json as _json
        out = []
        for pj, cnt, ts in rows:
            try:
                parsed = _json.loads(pj)
            except (ValueError, TypeError):
                continue
            out.append({"profile": parsed, "message_count": cnt, "recorded_at": ts})
        return out

    # ── Topic threading ──────────────────────────────────

    def get_group_threads(self, group_id: str, day: str | None = None,
                          max_gap_minutes: int = 10,
                          limit: int = 300) -> list[dict[str, Any]]:
        """Group a transcript into topic threads.

        A group chat runs several conversations at once, so a flat timeline is
        hard to read (and hard for the model to reason about). Messages are
        clustered by: does this reply to something already in the current
        thread, or did the conversation pause long enough to be a new topic.
        """
        max_gap = self._clamp_int(max_gap_minutes, 10, 1, 240)
        limit = self._clamp_int(limit, 300, 10, 1000)

        where = ["group_id = ?"]
        params: list[Any] = [group_id]
        if day:
            where.append("date(timestamp) = ?")
            params.append(day)
        clause = " AND ".join(where)

        try:
            rows = self.fetch_data(
                "SELECT user_name, content, timestamp, message_seq, reply_to_seq, "
                "       IFNULL(ts_exact, (julianday(timestamp) - 2440587.5) * 86400.0) AS sk, "
                "       0 AS is_bot FROM group_messages "
                f"WHERE {clause} ORDER BY sk ASC LIMIT ?",
                tuple(params) + (limit,),
            )
        except sqlite3.Error:
            logger.exception("thread query failed")
            return []

        threads: list[dict[str, Any]] = []
        current: dict[str, Any] | None = None
        prev_sk: float | None = None

        for user_name, content, ts, seq, reply_seq, sk, is_bot in rows:
            replies_into_current = (
                current is not None and reply_seq is not None
                and str(reply_seq) in current["seqs"]
            )
            gap_too_big = prev_sk is not None and (sk - prev_sk) > max_gap * 60

            if current is None or (gap_too_big and not replies_into_current):
                current = {"index": len(threads) + 1, "start": ts, "end": ts,
                           "messages": [], "seqs": set(), "participants": set()}
                threads.append(current)

            current["messages"].append({
                "user_name": user_name, "content": content, "timestamp": ts,
                "message_seq": seq, "reply_to_seq": reply_seq, "is_bot": bool(is_bot),
            })
            if seq is not None:
                current["seqs"].add(str(seq))
            current["participants"].add(user_name)
            current["end"] = ts
            prev_sk = sk

        for t in threads:
            t["participants"] = sorted(p for p in t["participants"] if p)
            t["seqs"] = len(t["seqs"])
            t["size"] = len(t["messages"])
            t["title"] = _thread_title(t["messages"])
        return threads

    # ── AI usage metrics ─────────────────────────────────

    # Peak hours are 01:00-04:00 and 06:00-10:00 UTC, Mon-Fri; off-peak is half.
    _PEAK_HOURS = (1, 2, 3, 6, 7, 8, 9)

    @classmethod
    def _is_peak(cls, utc_hour: Any, utc_weekday: Any) -> bool:
        try:
            hour, weekday = int(utc_hour), int(utc_weekday)
        except (TypeError, ValueError):
            return False
        return weekday < 5 and hour in cls._PEAK_HOURS

    @classmethod
    def estimate_cost_usd(cls, *, cache_hit: int, cache_miss: int, output: int,
                          utc_hour: Any = None, utc_weekday: Any = None) -> float:
        """Cost estimate in USD from Config's per-1M rates (off-peak halved)."""
        from config import Config

        factor = 1.0 if cls._is_peak(utc_hour, utc_weekday) else 0.5
        return (
            cache_hit / 1_000_000 * Config.AI_PRICE_CACHE_HIT
            + cache_miss / 1_000_000 * Config.AI_PRICE_CACHE_MISS
            + output / 1_000_000 * Config.AI_PRICE_OUTPUT
        ) * factor

    def record_ai_call(self, entry: dict[str, Any]) -> None:
        """Append one instrumented API call (see ai_metrics.record)."""
        cols = ("source", "kind", "model", "provider", "group_id", "prompt_tokens",
                "completion_tokens", "reasoning_tokens", "cache_hit_tokens",
                "cache_miss_tokens", "latency_ms", "success", "error",
                "utc_hour", "utc_weekday")
        self.deposit(
            "ai_calls",
            "(" + ", ".join(cols) + ")",
            "(" + ", ".join("?" * len(cols)) + ")",
            tuple(entry.get(c) for c in cols),
        )

    def get_ai_metrics(self, hours: int = 24) -> dict[str, Any]:
        """Aggregated AI usage for the dashboard: volume, latency, cost, errors."""
        hours = self._clamp_int(hours, 24, 1, 24 * 30)
        try:
            rows = self.fetch_data(
                "SELECT timestamp, source, kind, model, prompt_tokens, "
                "       completion_tokens, reasoning_tokens, cache_hit_tokens, "
                "       cache_miss_tokens, latency_ms, success, error, "
                "       utc_hour, utc_weekday "
                "FROM ai_calls WHERE timestamp >= datetime('now','localtime',?) "
                "ORDER BY id DESC LIMIT 20000",
                (f"-{hours} hours",),
            )
        except sqlite3.Error:
            logger.exception("ai metrics query failed")
            rows = []

        empty = {
            "hours": hours,
            "totals": {"calls": 0, "failed": 0, "success_rate": 100.0,
                       "prompt_tokens": 0, "completion_tokens": 0,
                       "reasoning_tokens": 0, "cache_hit_tokens": 0,
                       "cache_miss_tokens": 0, "tokens": 0, "cost_usd": 0.0},
            "latency": {"avg_ms": 0, "p50_ms": 0, "p95_ms": 0, "max_ms": 0},
            "by_source": [],
            # Always 24 buckets so consumers never special-case the empty shape.
            "hourly": [{"hour": h, "calls": 0, "tokens": 0} for h in range(24)],
            "recent_errors": [],
        }
        if not rows:
            return empty

        totals = {"calls": len(rows), "failed": 0, "prompt_tokens": 0,
                  "completion_tokens": 0, "reasoning_tokens": 0,
                  "cache_hit_tokens": 0, "cache_miss_tokens": 0, "cost_usd": 0.0}
        latencies: list[int] = []
        by_source: dict[str, dict[str, Any]] = {}
        hourly = {h: {"hour": h, "calls": 0, "tokens": 0} for h in range(24)}
        errors: list[dict[str, Any]] = []

        for (ts, source, kind, model, pt, ct, rt, hit, miss, latency,
             success, error, uhour, uwday) in rows:
            pt, ct, rt = int(pt or 0), int(ct or 0), int(rt or 0)
            hit, miss = int(hit or 0), int(miss or 0)
            latency = int(latency or 0)
            tokens = pt + ct
            cost = self.estimate_cost_usd(cache_hit=hit, cache_miss=miss,
                                          output=ct, utc_hour=uhour, utc_weekday=uwday)

            totals["prompt_tokens"] += pt
            totals["completion_tokens"] += ct
            totals["reasoning_tokens"] += rt
            totals["cache_hit_tokens"] += hit
            totals["cache_miss_tokens"] += miss
            totals["cost_usd"] += cost
            if not success:
                totals["failed"] += 1
                if len(errors) < 10:
                    errors.append({"timestamp": ts, "source": source or "?",
                                   "error": (error or "")[:160]})
            if success:
                latencies.append(latency)

            bucket = by_source.setdefault(source or "unknown", {
                "source": source or "unknown", "calls": 0, "failed": 0,
                "tokens": 0, "cost_usd": 0.0, "latency_ms": 0,
            })
            bucket["calls"] += 1
            bucket["failed"] += 0 if success else 1
            bucket["tokens"] += tokens
            bucket["cost_usd"] += cost
            bucket["latency_ms"] += latency

            hour = int(str(ts)[11:13]) if ts else 0
            if 0 <= hour < 24:
                hourly[hour]["calls"] += 1
                hourly[hour]["tokens"] += tokens

        latencies.sort()
        def pct(p: float) -> int:
            if not latencies:
                return 0
            idx = min(len(latencies) - 1, int(round((len(latencies) - 1) * p)))
            return latencies[idx]

        for bucket in by_source.values():
            bucket["avg_ms"] = round(bucket["latency_ms"] / bucket["calls"]) if bucket["calls"] else 0
            bucket["cost_usd"] = round(bucket["cost_usd"], 4)
            bucket.pop("latency_ms", None)

        totals["tokens"] = totals["prompt_tokens"] + totals["completion_tokens"]
        totals["cost_usd"] = round(totals["cost_usd"], 4)
        totals["success_rate"] = round(
            (totals["calls"] - totals["failed"]) / totals["calls"] * 100, 1
        ) if totals["calls"] else 100.0

        return {
            "hours": hours,
            "totals": totals,
            "latency": {
                "avg_ms": round(sum(latencies) / len(latencies)) if latencies else 0,
                "p50_ms": pct(0.50),
                "p95_ms": pct(0.95),
                "max_ms": latencies[-1] if latencies else 0,
            },
            "by_source": sorted(by_source.values(), key=lambda b: b["calls"], reverse=True),
            "hourly": [hourly[h] for h in range(24)],
            "recent_errors": errors,
        }

    def clean_orphaned_history(self, user_id: str, group_id: str | None) -> int:
        """Remove assistant messages with tool_calls but no follow-up tool response.
        Returns number of rows deleted."""
        try:
            # Find assistant rows that have tool_calls but no matching tool row after them
            if group_id:
                rows = self.fetch_data(
                    "SELECT id, tool_calls FROM history WHERE user_id=? AND group_id=? ORDER BY id",
                    (user_id, group_id),
                )
            else:
                rows = self.fetch_data(
                    "SELECT id, tool_calls FROM history WHERE user_id=? AND group_id IS NULL ORDER BY id",
                    (user_id,),
                )
            deleted = 0
            for i, (row_id, tc) in enumerate(rows):
                if tc and i + 1 < len(rows):
                    next_row = rows[i + 1]
                    # Next row should be a tool response; if tool_calls is empty, it's orphaned
                    # We can't easily check the next row's role here, so just flag rows
                    pass
                # Simple approach: delete tool rows with empty tool_call_id
                if not tc:  # no tool_calls, skip
                    continue
            return deleted
        except Exception:
            logger.exception("clean_orphaned_history failed")
            return 0

    def validate_and_clean_history(self, user_id: str, group_id: str | None) -> None:
        """Remove history entries that would cause DeepSeek 400 errors."""
        try:
            if group_id:
                rows = self.fetch_data(
                    "SELECT id, role, tool_calls, tool_call_id FROM history "
                    "WHERE user_id=? AND group_id=? ORDER BY id",
                    (user_id, group_id),
                )
            else:
                rows = self.fetch_data(
                    "SELECT id, role, tool_calls, tool_call_id FROM history "
                    "WHERE user_id=? AND group_id IS NULL ORDER BY id",
                    (user_id,),
                )
            ids_to_delete: list[int] = []

            for i, row in enumerate(rows):
                row_id, role, tc, tci = row[0], row[1], row[2], row[3]
                if role == "assistant" and tc:
                    nxt = rows[i + 1] if i + 1 < len(rows) else None
                    # nxt = (id, role, tool_calls, tool_call_id), index 1=role, 3=tci
                    if not nxt or nxt[1] != "tool" or not nxt[3]:
                        ids_to_delete.append(row_id)
                elif role == "tool":
                    if not tci:
                        ids_to_delete.append(row_id)
                    elif i == 0:
                        ids_to_delete.append(row_id)
                    else:
                        prev = rows[i - 1]
                        if prev[1] != "assistant" or not prev[2]:
                            ids_to_delete.append(row_id)

            for rid in ids_to_delete:
                self.execute_action("DELETE FROM history WHERE id=?", (rid,))
            if ids_to_delete:
                logger.warning(
                    "Cleaned %d orphaned history rows for user %s", len(ids_to_delete), user_id,
                )
        except Exception:
            logger.exception("validate_and_clean_history failed")

    # ── Group member cache ─────────────────────────────

    def seed_group_members(
        self, group_id: str, members: list[dict[str, Any]],
    ) -> None:
        """Cache group member list from LLBot API."""
        self._member_cache[group_id] = [
            {
                "user_id": str(m.get("user_id", "")),
                "user_name": str(m.get("nickname", "") or m.get("card", "") or ""),
                "role": str(m.get("role", "")),
            }
            for m in members
            if m.get("user_id")
        ]
        logger.info("Cached %d members for group %s", len(self._member_cache[group_id]), group_id)

    def find_member_by_name(
        self, group_id: str, name: str,
    ) -> tuple[str | None, str | None]:
        """Search cached members + DB for a name. Returns (qq, display_name)."""
        # Try DB first (real messages with accurate names)
        result = self.find_user_by_name(group_id, name)
        if result:
            # Get QQ number from DB
            rows = self.fetch_data(
                "SELECT user_id FROM group_messages WHERE group_id=? AND user_name=? ORDER BY id DESC LIMIT 1",
                (group_id, result),
            )
            if rows:
                return (rows[0][0], result)

        # Try cached member list
        cached = self._member_cache.get(group_id, [])
        for m in cached:
            if name in m["user_name"] or m["user_name"] == name:
                return (m["user_id"], m["user_name"])

        return (None, None)

    def find_member_by_role(
        self, group_id: str, role: str,
    ) -> tuple[str | None, str | None]:
        """Search cached members + DB for a role. Returns (qq, display_name)."""
        # Try DB first
        result = self.find_user_by_role(group_id, role)
        if result:
            rows = self.fetch_data(
                "SELECT user_id FROM group_messages WHERE group_id=? AND user_name=? ORDER BY id DESC LIMIT 1",
                (group_id, result),
            )
            if rows:
                return (rows[0][0], result)

        # Try cached member list
        cached = self._member_cache.get(group_id, [])
        for m in cached:
            if m["role"] == role:
                return (m["user_id"], m["user_name"])
        # Owner fallback for admin role
        if role == "admin":
            for m in cached:
                if m["role"] == "owner":
                    return (m["user_id"], m["user_name"])

        return (None, None)

    def find_user_by_role(
        self, group_id: str, role: str,
    ) -> str | None:
        """Find a user in group by role (owner/admin)."""
        try:
            rows = self.fetch_data(
                "SELECT DISTINCT user_name FROM group_messages "
                "WHERE group_id=? AND user_role=? ORDER BY id DESC LIMIT 1",
                (group_id, role),
            )
            return rows[0][0] if rows else None
        except Exception:
            return None

    def find_user_by_name(
        self, group_id: str, name: str,
    ) -> str | None:
        """Fuzzy find a user name in group messages."""
        try:
            rows = self.fetch_data(
                "SELECT user_name, COUNT(*) as cnt FROM group_messages "
                "WHERE group_id=? AND (user_name LIKE ? OR user_name = ?) "
                "GROUP BY user_name ORDER BY cnt DESC LIMIT 3",
                (group_id, f"%{name}%", name),
            )
            return rows[0][0] if rows else None
        except Exception:
            return None

    def get_active_users(
        self, group_id: str, min_messages: int = 10,
    ) -> list[tuple[Any, ...]]:
        return self.fetch_data(
            "SELECT user_id, user_name, COUNT(*) as cnt FROM group_messages "
            "WHERE group_id = ? GROUP BY user_id HAVING cnt >= ? ORDER BY cnt DESC",
            (group_id, min_messages),
        )

    def get_latest_user_name(self, user_id: str, group_id: str | None = None) -> str | None:
        """Return the most recent user_name for a user_id from group_messages."""
        if group_id:
            rows = self.fetch_data(
                "SELECT user_name FROM group_messages WHERE user_id=? AND group_id=? "
                "ORDER BY id DESC LIMIT 1",
                (user_id, group_id),
            )
        else:
            rows = self.fetch_data(
                "SELECT user_name FROM group_messages WHERE user_id=? "
                "ORDER BY id DESC LIMIT 1",
                (user_id,),
            )
        return rows[0][0] if rows else None

    # ── User profiles ──────────────────────────────────

    def save_user_profile(
        self, user_id: str, user_name: str,
        profile_json: str, message_count: int, group_id: str = "",
    ) -> None:
        """保存这个用户**唯一**的那份画像。

        `group_id` 只写进历史快照（记录上一次的印象是从哪个群来的），画像本身
        不再按群区分 —— 同一个人在哪个群、私聊里说的话，都汇总到同一份。
        """
        # Use the latest user_name from group_messages if available（全局最新昵称）
        latest = self.get_latest_user_name(user_id)
        effective_name = latest or user_name
        # Long-term memory: keep what we believed before, so the bot can say
        # "you mentioned X before" instead of only knowing the latest snapshot.
        try:
            previous = self.fetch_data(
                "SELECT profile_json FROM user_profiles WHERE user_id = ?",
                (user_id,),
            )
            if previous and previous[0][0] and previous[0][0] != profile_json:
                self.execute_action(
                    "INSERT INTO profile_history (user_id, group_id, profile_json, message_count) "
                    "VALUES (?, ?, ?, ?)",
                    (user_id, group_id or "", previous[0][0], message_count),
                )
        except sqlite3.Error:
            logger.debug("profile history snapshot failed", exc_info=True)

        self.execute_action(
            "INSERT INTO user_profiles (user_id, user_name, profile_json, message_count, last_updated) "
            "VALUES (?, ?, ?, ?, datetime('now', 'localtime')) "
            "ON CONFLICT(user_id) DO UPDATE SET "
            "user_name=excluded.user_name, profile_json=excluded.profile_json, "
            "message_count=excluded.message_count, last_updated=datetime('now', 'localtime')",
            (user_id, effective_name, profile_json, message_count),
        )

    def get_user_profile(self, user_id: str) -> dict[str, Any] | None:
        """这个用户的画像 —— 全局唯一一份，不按群区分。"""
        rows = self.fetch_data(
            "SELECT profile_json, user_name, message_count, last_updated "
            "FROM user_profiles WHERE user_id = ?",
            (user_id,),
        )
        if not rows:
            return None
        import json
        try:
            profile = json.loads(rows[0][0])
        except (json.JSONDecodeError, TypeError):
            profile = {}
        # Resolve current user name from group_messages (handles nick changes)
        latest_name = self.get_latest_user_name(user_id)
        return {
            "profile": profile,
            "user_name": latest_name or rows[0][1],
            "message_count": rows[0][2],
            "last_updated": rows[0][3],
        }

    # ── Tool usage tracking ────────────────────────────

    def record_tool_usage(self, tool_name: str, user_id: str, group_id: str | None,
                          arguments: str = "", result: str = "",
                          reasoning: str = "") -> None:
        self.deposit(
            "tool_usage",
            "(tool_name, user_id, group_id, arguments, result, reasoning)",
            "(?, ?, ?, ?, ?, ?)",
            (tool_name, user_id, group_id, arguments[:500], result[:500],
             reasoning[:2000]),
        )

    def start_dsh_task(self, user_id: str, group_id: str | None,
                       session_key: str = "") -> int:
        """插入一条 running 行，返回 id；结束时用 finish_dsh_task 更新。"""
        with self.get_connect() as connect:
            cur = connect.execute(
                "INSERT INTO tool_usage (tool_name, user_id, group_id, status, "
                "session_key, timestamp) VALUES ('dsh_agent', ?, ?, 'running', ?, "
                "datetime('now','localtime'))",
                (user_id, group_id, session_key or ""),
            )
            return int(cur.lastrowid or 0)

    def finish_dsh_task(self, task_id: int, *, status: str, duration_ms: int,
                        session_recovered: int = -1, queue_wait_ms: int = 0,
                        error: str = "", arguments: str = "", result: str = "",
                        reasoning: str = "") -> None:
        if not task_id:
            return
        with self.get_connect() as connect:
            connect.execute(
                "UPDATE tool_usage SET status=?, duration_ms=?, session_recovered=?, "
                "queue_wait_ms=?, error=?, arguments=?, result=?, reasoning=? WHERE id=?",
                (status, max(0, int(duration_ms)),
                 max(-1, min(1, int(session_recovered))),
                 max(0, int(queue_wait_ms)), (error or "")[:300],
                 (arguments or "")[:500], (result or "")[:500],
                 (reasoning or "")[:2000], int(task_id)),
            )

    def mark_stale_dsh_tasks_interrupted(self, max_age_seconds: int | None = None) -> int:
        """把遗留 running 行改 interrupted。

        `max_age_seconds=None`：启动时调用，全部遗留行都算（重启让所有在跑的都没了）；
        传值：周期性 sweep 用，只清理运行时间超过阈值的行。
        """
        sql = (
            "UPDATE tool_usage SET status='interrupted', error='stale running' "
            "WHERE tool_name='dsh_agent' AND status='running'"
        )
        params: tuple[Any, ...] = ()
        if max_age_seconds is not None:
            sql += " AND timestamp < datetime('now','localtime', ?)"
            params = (f"-{max(0, int(max_age_seconds))} seconds",)
        with self.get_connect() as connect:
            cur = connect.execute(sql, params)
            return int(cur.rowcount or 0)

    def get_recent_tool_chain(self, group_id: str | None, user_id: str,
                              limit: int = 5) -> list[dict[str, Any]]:
        """The most recent tool invocations for a user, oldest-first.

        Backs the "what did you just do / what were you thinking" tool.
        """
        limit = self._clamp_int(limit, 5, 1, 20)
        try:
            rows = self.fetch_data(
                "SELECT tool_name, arguments, result, reasoning, timestamp "
                "FROM tool_usage WHERE user_id = ? AND IFNULL(group_id,'') = ? "
                "ORDER BY id DESC LIMIT ?",
                (user_id, group_id or "", limit),
            )
        except sqlite3.Error:
            logger.exception("tool chain query failed")
            return []
        return [
            {"tool_name": r[0], "arguments": r[1], "result": r[2],
             "reasoning": r[3], "timestamp": r[4]}
            for r in reversed(rows)
        ]


    def get_tool_stats(self) -> list[tuple[Any, ...]]:
        return self.fetch_data(
            "SELECT tool_name, COUNT(*) as cnt FROM tool_usage GROUP BY tool_name ORDER BY cnt DESC"
        )

    def get_total_stats(self) -> dict[str, Any]:
        try:
            msgs = self.fetch_data("SELECT COUNT(*) FROM group_messages")[0][0]
        except Exception:
            msgs = 0
        try:
            chats = self.fetch_data("SELECT COUNT(*) FROM history")[0][0]
        except Exception:
            chats = 0
        try:
            tarots = self.fetch_data("SELECT COUNT(*) FROM tarot_history")[0][0]
        except Exception:
            tarots = 0
        try:
            profiles = self.fetch_data("SELECT COUNT(*) FROM user_profiles")[0][0]
        except Exception:
            profiles = 0
        try:
            stickers = self.fetch_data("SELECT COUNT(*) FROM tarot_content")[0][0]
        except Exception:
            stickers = 0
        return {
            "group_messages": msgs,
            "chat_turns": chats,
            "tarot_draws": tarots,
            "user_profiles": profiles,
            "tarot_cards": stickers,
        }

    # ── Generic key/value state ────────────────────────────
    def get_state(self, key: str, default: str = "") -> str:
        try:
            rows = self.fetch_data("SELECT value FROM app_state WHERE key = ?", (key,))
        except sqlite3.Error:
            return default
        return rows[0][0] if rows else default

    def set_state(self, key: str, value: str) -> None:
        try:
            self.execute_action(
                "INSERT INTO app_state (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
        except sqlite3.Error:
            logger.exception("app_state write failed for %s", key)

    # ── Amp heads (箱头库) ─────────────────────────────────    # `source` records where a row came from: 'manual' (the curated file) or
    # 'wikipedia' (crawled). It matters because the two have very different
    # reliability, and the push says which one you are looking at.
    AMP_HEAD_FIELDS = (
        "brand", "model", "year", "origin", "kind", "power", "tubes",
        "tone", "price", "famous", "tip", "source", "source_url", "fetched_at",
    )

    def get_all_history(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.fetch_data(
            "SELECT user_id, group_id, role, substr(content,1,200), tool_calls, "
            "       timestamp, reasoning "
            "FROM history ORDER BY id DESC LIMIT ?", (limit,)
        )
        return [
            {"user_id": r[0], "group_id": r[1], "role": r[2],
             "content": r[3], "has_tools": bool(r[4]), "time": r[5],
             "tool_calls": r[4] or "", "reasoning": r[6] or ""}
            for r in rows
        ]

    def get_all_tarot_history(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.fetch_data(
            "SELECT user_id, card_name, timestamp FROM tarot_history ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        return [{"user_id": r[0], "card": r[1], "time": r[2]} for r in rows]

    # ── 共同记忆 ─────────────────────────────────────────

    MEMORY_KEEP = 5        # 每人最多留几条

    def add_profile_memory(self, user_id: str, content: str, kind: str = "event") -> bool:
        """记一条「你和这个人之间**具体**发生过的事」。

        比画像标签有用得多：标签说「直率」，记忆说「上周答应帮他听一段录音」。
        同一个 content 不重复记。
        """
        content = (content or "").strip()[:200]
        if not user_id or len(content) < 2:
            return False
        try:
            dup = self.fetch_data(
                "SELECT id FROM profile_memories WHERE user_id=? AND content=?",
                (user_id, content),
            )
            if dup:
                return False
            self.execute_action(
                "INSERT INTO profile_memories (user_id, content, kind) VALUES (?,?,?)",
                (user_id, content, kind),
            )
            self._prune_memories(user_id)
            return True
        except sqlite3.Error:
            logger.debug("add_profile_memory failed", exc_info=True)
            return False

    def _prune_memories(self, user_id: str) -> None:
        """超出上限就淘汰「最久没用过」的。"""
        try:
            rows = self.fetch_data(
                "SELECT id FROM profile_memories WHERE user_id=? "
                "ORDER BY IFNULL(last_used_at, created_at) DESC, id DESC",
                (user_id,),
            )
            if len(rows) > self.MEMORY_KEEP:
                stale = [r[0] for r in rows[self.MEMORY_KEEP:]]
                marks = ",".join("?" * len(stale))
                self.execute_action(
                    f"DELETE FROM profile_memories WHERE id IN ({marks})", tuple(stale),
                )
        except sqlite3.Error:
            logger.debug("prune memories failed", exc_info=True)

    def get_profile_memories(self, user_id: str, limit: int = 3) -> list[dict[str, Any]]:
        """取几条可以提的记忆。

        排序刻意用「**最久没提过的优先**」：老是复读同一条梗比不提还烦。
        没用过的排最前，其次是最久以前用过的。
        """
        try:
            rows = self.fetch_data(
                "SELECT id, content, kind FROM profile_memories WHERE user_id=? "
                "ORDER BY CASE WHEN last_used_at IS NULL THEN 0 ELSE 1 END, "
                "         last_used_at, id DESC LIMIT ?",
                (user_id, limit),
            )
        except sqlite3.Error:
            return []
        return [{"id": r[0], "content": r[1], "kind": r[2]} for r in rows]

    def mark_memory_used(self, ids: Any) -> None:
        """提过就记一下，下次优先换别的。"""
        ids = [i for i in (ids or []) if i]
        if not ids:
            return
        marks = ",".join("?" * len(ids))
        try:
            self.execute_action(
                f"UPDATE profile_memories SET "
                f"last_used_at=datetime('now','localtime'), used_count=used_count+1 "
                f"WHERE id IN ({marks})",
                tuple(ids),
            )
        except sqlite3.Error:
            logger.debug("mark_memory_used failed", exc_info=True)

    def get_all_profiles(self) -> list[dict[str, Any]]:
        rows = self.fetch_data(
            "SELECT user_id, user_name, profile_json, message_count, last_updated FROM user_profiles ORDER BY message_count DESC"
        )
        import json
        result = []
        for r in rows:
            try:
                p = json.loads(r[2])
            except (json.JSONDecodeError, TypeError):
                p = {}
            result.append({
                "user_id": r[0], "user_name": r[1],
                "profile": p, "msg_count": r[3], "updated": r[4],
            })
        return result

    # ── Stickers ──────────────────────────────────────

    def insert_sticker(self, filename: str, file_hash: str, file_size: int,
                       source_group_id: str = "", source_user_id: str = "") -> None:
        self.execute_action(
            "INSERT OR IGNORE INTO stickers (filename, file_hash, file_size, source_group_id, source_user_id) VALUES (?, ?, ?, ?, ?)",
            (filename, file_hash, file_size, source_group_id or None, source_user_id or None),
        )

    def update_sticker_category(self, filename: str, category: str, content_desc: str = "", emotion: str = "") -> None:
        self.execute_action(
            "UPDATE stickers SET category=?, content_desc=?, emotion=?, categorized_at=datetime('now','localtime') WHERE filename=?",
            (category, content_desc, emotion, filename),
        )

    def get_stickers(self, category: str = "") -> list[dict[str, Any]]:
        if category:
            rows = self.fetch_data(
                "SELECT filename, file_hash, category, content_desc, emotion, file_size, collected_at FROM stickers WHERE category=? ORDER BY collected_at DESC",
                (category,),
            )
        else:
            rows = self.fetch_data(
                "SELECT filename, file_hash, category, content_desc, emotion, file_size, collected_at FROM stickers ORDER BY collected_at DESC"
            )
        return [{"filename": r[0], "file_hash": r[1], "category": r[2],
                 "content_desc": r[3], "emotion": r[4], "file_size": r[5],
                 "collected_at": r[6]} for r in rows]

    def get_uncategorized_stickers(self) -> list[tuple[Any, ...]]:
        return self.fetch_data(
            "SELECT filename, file_hash FROM stickers WHERE category='未分类' OR category='' ORDER BY collected_at DESC"
        )

    def count_stickers_by_category(self) -> list[tuple[Any, ...]]:
        return self.fetch_data(
            "SELECT category, COUNT(*) FROM stickers GROUP BY category ORDER BY COUNT(*) DESC"
        )

    def get_group_profiles(self, group_id: str) -> list[dict[str, Any]]:
        """本群成员的画像 —— **内容是那个人的全局统一画像**。

        `group_id` 在这里只决定「谁在这个群露过面」，不再决定「用哪一份画像」。
        所以同一个人在别的群说过的话、在私聊里说过的话，都会体现在他在这里呈现
        出来的印象里 —— 那正是画像该有的样子：了解的是这个人，不是「这个人在本
        群的样子」。

        排序仍按**本群**的发言量，因为「群里这些人」的轻重缓急取决于他在这个群
        有多活跃；`message_count` 返回的也是本群条数。
        """
        rows = self.fetch_data(
            "SELECT m.user_id, p.user_name, p.profile_json, m.cnt "
            "FROM (SELECT user_id, COUNT(*) AS cnt FROM group_messages "
            "       WHERE group_id = ? GROUP BY user_id) m "
            "JOIN user_profiles p ON p.user_id = m.user_id "
            "ORDER BY m.cnt DESC LIMIT 20",
            (group_id,),
        )
        import json
        profiles = []
        for user_id, user_name, pj, cnt in rows:
            try:
                p = json.loads(pj)
            except (json.JSONDecodeError, TypeError):
                p = {}
            # Resolve current user name from group_messages (handles nick changes)
            latest_name = self.get_latest_user_name(user_id)
            profiles.append({
                "user_id": user_id,
                "user_name": latest_name or user_name,
                "profile": p,
                "message_count": cnt,
            })
        return profiles

    def cleanup_orphan_stickers(self, sticker_dir: str) -> int:
        """Remove DB entries for stickers whose files no longer exist on disk.
        Returns number of removed records."""
        import os as _os
        try:
            rows = self.fetch_data("SELECT filename FROM stickers")
            disk_files = set(_os.listdir(sticker_dir))
            orphans = [r[0] for r in rows if r[0] not in disk_files]
            for fname in orphans:
                self.execute_action("DELETE FROM stickers WHERE filename = ?", (fname,))
            if orphans:
                logger.info("Cleaned %d orphan sticker DB records", len(orphans))
            return len(orphans)
        except Exception:
            logger.exception("Failed to clean orphan stickers")
            return 0

    # ── Group purge ─────────────────────────────────────
    # Tables with a real group_id column: everything here is scoped to one
    # group and can be deleted outright.
    _GROUP_SCOPED: tuple[tuple[str, str], ...] = (
        ("group_messages", "群消息"),
        ("history", "对话记录"),
        ("reminders", "提醒"),
        ("tool_usage", "工具调用"),
        ("user_affection", "好感度"),
        ("user_affection_log", "好感度流水"),
        ("group_rate_limits", "限流配置"),
    )
    # 注意 user_profiles 不在上面：画像是**全局一份**，不再挂在某个群下。
    # 直接按群删会连带抹掉他在别的群和私聊里积累的印象。只在这个群说过话的
    # 人，删完之后画像成了无源之水，由 _orphaned_profiles 单独收拾。

    def _would_orphan_profiles(self, gid: str, users: list[str]) -> list[str]:
        """删掉本群消息后，画像会失去全部依据的用户（删除前预览用）。"""
        out = []
        for uid in users:
            try:
                total = self.count_user_messages(uid)
                here = self.fetch_data(
                    "SELECT COUNT(*) FROM group_messages WHERE user_id = ? AND group_id = ?",
                    (uid, gid),
                )[0][0]
            except (sqlite3.Error, IndexError):
                continue
            if total and total == here:
                out.append(uid)
        return out

    def _orphaned_profiles(self, users: list[str]) -> list[str]:
        """这些用户里已经一条消息都不剩的（删除后收拾用）。"""
        out = []
        for uid in users:
            try:
                if not self.count_user_messages(uid):
                    out.append(uid)
            except (sqlite3.Error, IndexError):
                continue
        return out

    def _group_user_ids(self, group_id: str) -> list[str]:
        """Distinct users that ever spoke in this group."""
        try:
            return [r[0] for r in self.fetch_data(
                "SELECT DISTINCT user_id FROM group_messages WHERE group_id = ?",
                (str(group_id),),
            )]
        except sqlite3.Error:
            return []

    def group_purge_preview(self, group_id: str) -> dict[str, int]:
        """Row counts purge_group() would delete, for the confirm dialog.

        `users` / `user_settings` are per-user artifacts that
        are NOT group-scoped in the schema (a user can be in several groups),
        so they are reported separately and clearly.
        """
        gid = str(group_id)
        counts: dict[str, int] = {}
        for table, label in self._GROUP_SCOPED:
            try:
                counts[table] = self.fetch_data(
                    f"SELECT COUNT(*) FROM {table} WHERE group_id = ?", (gid,)
                )[0][0]
            except (sqlite3.Error, IndexError):
                counts[table] = 0
        try:
            counts["group_settings"] = self.fetch_data(
                "SELECT COUNT(*) FROM feature_settings WHERE scope_type='group' AND scope_id = ?",
                (gid,),
            )[0][0]
        except (sqlite3.Error, IndexError):
            counts["group_settings"] = 0

        users = self._group_user_ids(gid)
        counts["users"] = len(users)
        # 画像不再按群删，只清掉「删完就没依据了」的那些人
        counts["user_profiles"] = len(self._would_orphan_profiles(gid, users))
        counts["user_settings"] = 0
        if users:
            marks = ",".join("?" * len(users))
            try:
                counts["user_settings"] = self.fetch_data(
                    f"SELECT COUNT(*) FROM feature_settings "
                    f"WHERE scope_type='user' AND scope_id IN ({marks})",
                    tuple(users),
                )[0][0]
            except (sqlite3.Error, IndexError):
                pass
        return counts

    def purge_group(self, group_id: str) -> dict[str, int]:
        """Delete everything belonging to a group.

        Covers all group-scoped tables plus the per-user artifacts of members
        seen in this group (profiles/affection are group-scoped already;
        per-user toggles are not). Sticker files are a
        global gallery and are intentionally left alone.
        """
        gid = str(group_id)
        deleted: dict[str, int] = {}
        users = self._group_user_ids(gid)

        for table, label in self._GROUP_SCOPED:
            try:
                n = self.fetch_data(
                    f"SELECT COUNT(*) FROM {table} WHERE group_id = ?", (gid,)
                )[0][0]
                self.execute_action(f"DELETE FROM {table} WHERE group_id = ?", (gid,))
                deleted[table] = n
            except (sqlite3.Error, IndexError):
                logger.exception("purge_group: failed to clear %s", table)

        try:
            self.execute_action(
                "DELETE FROM feature_settings WHERE scope_type='group' AND scope_id = ?",
                (gid,),
            )
        except sqlite3.Error:
            logger.exception("purge_group: failed to clear group feature settings")

        # 画像跟着「人」走，不跟着群走 —— 但删完本群消息后一条依据都不剩的人，
        # 画像要一起清掉（否则就是拿已删数据留着他的画像）。
        orphans = self._orphaned_profiles(users)
        if orphans:
            marks = ",".join("?" * len(orphans))
            try:
                self.execute_action(
                    f"DELETE FROM user_profiles WHERE user_id IN ({marks})",
                    tuple(orphans),
                )
                deleted["user_profiles"] = len(orphans)
            except sqlite3.Error:
                logger.exception("purge_group: failed to clear orphaned profiles")

        if users:
            marks = ",".join("?" * len(users))
            for sql, params, key in (
                (f"DELETE FROM feature_settings WHERE scope_type='user' AND scope_id IN ({marks})",
                 tuple(users), "user_settings"),
            ):
                try:
                    self.execute_action(sql, params)
                    deleted[key] = len(users)
                except sqlite3.Error:
                    logger.exception("purge_group: failed to clear %s", key)

        self._member_cache.pop(gid, None)
        logger.info("Purged group %s: %s", gid, deleted)
        return deleted
