"""模型归属：每条机器人回复是谁生成的。

三处呈现都要覆盖：

1. `history` 加 `provider` / `model`（+ 回放用的 `fallback`），迁移在每次启动
   都跑，必须幂等，老数据留空串；
2. `get_all_history` 把两个字段带给 `/api/history`；
3. `explain_self` 在「时间」后面印「模型：」，老数据整节省略，回落的说明原因，
   没思维链时不再把 Gemini 说成「思考模式被关掉了」。

最要紧的那条不变量：归属是元数据，**不是 prompt**。`history` 每轮都会回灌给
模型，这三列绝不能进 `to_messages`。
"""
from __future__ import annotations

import sqlite3

from chat_history import save_turn, to_messages
from database_manager import DatabaseManager

LEGACY_SCHEMA = """CREATE TABLE history(
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL,
    group_id TEXT, role TEXT NOT NULL, content TEXT NOT NULL,
    tool_calls TEXT, tool_call_id TEXT,
    timestamp DATETIME DEFAULT (datetime('now','localtime'))
)"""


def _columns(path: str) -> set[str]:
    conn = sqlite3.connect(path)
    try:
        return {r[1] for r in conn.execute("PRAGMA table_info(history)")}
    finally:
        conn.close()


class TestMigration:
    def test_new_db_has_attribution_columns(self, db_file):
        assert {"provider", "model", "fallback"} <= _columns(db_file)

    def test_migration_is_idempotent(self, db_file):
        """每次启动都会跑，第二次必须是空操作。"""
        DatabaseManager(db_file)
        DatabaseManager(db_file)
        assert {"provider", "model", "fallback"} <= _columns(db_file)

    def test_old_db_upgrades_without_losing_rows(self, tmp_path):
        path = str(tmp_path / "legacy.db")
        conn = sqlite3.connect(path)
        conn.execute(LEGACY_SCHEMA)
        conn.execute(
            "INSERT INTO history (user_id,role,content) VALUES ('u1','assistant','旧回复')")
        conn.commit()
        conn.close()

        DatabaseManager(path)

        conn = sqlite3.connect(path)
        try:
            row = conn.execute(
                "SELECT content, provider, model, fallback FROM history").fetchone()
        finally:
            conn.close()
        assert row[0] == "旧回复"
        assert row[1:] == ("", "", "")      # 空串，不是 NULL

    def test_half_migrated_db_still_starts(self, tmp_path):
        """只迁了一半（provider 有、model 没有）也不能炸。"""
        path = str(tmp_path / "partial.db")
        conn = sqlite3.connect(path)
        conn.execute(LEGACY_SCHEMA)
        conn.execute("ALTER TABLE history ADD COLUMN provider TEXT DEFAULT ''")
        conn.commit()
        conn.close()

        DatabaseManager(path)
        assert {"provider", "model", "fallback"} <= _columns(path)


class TestStorage:
    def test_deposit_round_trips_attribution(self, db):
        db.deposit_chat_history("assistant", "u1", "g1", "回复", "", "",
                                provider="deepseek", model="deepseek-chat")
        rec = db.get_all_history(10)[0]
        assert rec["provider"] == "deepseek"
        assert rec["model"] == "deepseek-chat"

    def test_attribution_is_optional(self, db):
        """老调用点什么都不传，必须照常工作。"""
        db.deposit_chat_history("assistant", "u1", "g1", "回复", "", "")
        rec = db.get_all_history(10)[0]
        assert rec["provider"] == "" and rec["model"] == ""

    def test_last_bot_turn_carries_attribution(self, db):
        db.deposit_chat_history("assistant", "u1", "g1", "回复", "", "",
                                provider="antigravity", model="gemini-4-hydrogen",
                                fallback="deepseek:quota")
        last = db.get_last_bot_turn("u1", "g1")
        assert last["provider"] == "antigravity"
        assert last["model"] == "gemini-4-hydrogen"
        assert last["fallback"] == "deepseek:quota"

    def test_last_bot_turn_without_attribution_is_empty(self, db):
        db.deposit_chat_history("assistant", "u1", "g1", "回复", "", "")
        last = db.get_last_bot_turn("u1", "g1")
        assert last["provider"] == "" and last["model"] == ""
        assert last["fallback"] == ""

    def test_save_turn_records_only_the_assistant_row(self, db):
        save_turn(db, "u1", "g1", "问题", "回答",
                  provider="deepseek", model="deepseek-chat")
        rows = {r["role"]: r for r in db.get_all_history(10)}
        assert rows["assistant"]["provider"] == "deepseek"
        assert rows["assistant"]["model"] == "deepseek-chat"
        assert rows["user"]["provider"] == "" and rows["user"]["model"] == ""

    def test_save_turn_records_the_fallback(self, db):
        save_turn(db, "u1", "g1", "问题", "回答", provider="deepseek",
                  model="deepseek-chat", fallback="antigravity:quota")
        assert db.get_last_bot_turn("u1", "g1")["fallback"] == "antigravity:quota"

    def test_oversized_values_are_capped(self, db):
        db.deposit_chat_history("assistant", "u1", "g1", "回复", "", "",
                                provider="p" * 500, model="m" * 500)
        rec = db.get_all_history(10)[0]
        assert len(rec["provider"]) == 64
        assert len(rec["model"]) == 128


class TestNeverInPrompt:
    """`history` 会回灌给模型；归属必须留在外面。"""

    def test_takeout_rows_keep_their_shape(self, db):
        db.deposit_chat_history("assistant", "u1", "g1", "回复", "", "",
                                provider="deepseek", model="deepseek-chat")
        rows = db.takeout_chat_history("u1", "g1")
        assert rows
        # 5 元组：role, content, tool_calls, tool_call_id, timestamp。
        # 往这条 SELECT 里加列会把 timestamp 挤出它的位置。
        assert all(len(row) == 5 for row in rows)

    def test_messages_carry_no_attribution(self, db):
        db.deposit_chat_history("user", "u1", "g1", "问题", "", "")
        db.deposit_chat_history("assistant", "u1", "g1", "回答", "", "",
                                provider="deepseek", model="deepseek-chat")
        blob = repr(to_messages(db.takeout_chat_history("u1", "g1")))
        assert "deepseek" not in blob
        assert "model" not in blob

    def test_no_select_star_on_history(self):
        """一个 `SELECT *` 就会让归属悄悄变成 prompt。"""
        import inspect
        import re

        import database_manager
        import profile_service

        pattern = r"SELECT\s+\*\s+FROM\s+history"
        assert not re.search(pattern, inspect.getsource(database_manager), re.I)
        assert not re.search(pattern, inspect.getsource(profile_service), re.I)


class TestReplayRendering:
    def _render(self, **fields):
        from ai_tools import ExplainSelfTool

        record = {"timestamp": "2026-12-19 01:10:00", "reasoning": "想了想",
                  "tool_calls": "", "content": "回复", "provider": "",
                  "model": "", "fallback": ""}
        record.update(fields)
        return ExplainSelfTool(None, None)._render(record)

    def test_model_section_follows_the_time_line(self):
        lines = self._render(provider="deepseek",
                             model="deepseek-v4.1-flash-1214").splitlines()
        time_at = next(i for i, line in enumerate(lines) if line.startswith("时间："))
        assert lines[time_at + 1].startswith("模型：")
        assert "DeepSeek V4.1 Flash" in lines[time_at + 1]

    def test_model_section_is_omitted_on_old_rows(self):
        text = self._render()
        assert "模型：" not in text
        assert "（空）" not in text

    def test_unknown_model_id_is_shown_raw_not_guessed(self):
        text = self._render(provider="deepseek", model="mystery-model")
        assert "模型：mystery-model" in text

    def test_recorded_fallback_explains_quota(self):
        text = self._render(provider="deepseek", model="deepseek-chat",
                            fallback="antigravity:quota")
        assert "↳ Gemini 额度耗尽后自动回落" in text

    def test_recorded_fallback_explains_timeout(self):
        text = self._render(provider="deepseek", model="deepseek-chat",
                            fallback="antigravity:timeout")
        assert "↳ Gemini 超时后自动回落" in text

    def test_unknown_fallback_reason_is_not_invented(self):
        text = self._render(provider="deepseek", model="deepseek-chat",
                            fallback="antigravity:upstream_5xx")
        assert "upstream_5xx" in text
        assert "额度耗尽" not in text

    def test_no_fallback_note_when_provider_matches_config(self):
        """没记录回落、且当时就是现在这个后端：多说一句都是噪音。"""
        text = self._render(provider="deepseek", model="deepseek-chat")
        assert "回落" not in text

    def test_gemini_missing_chain_is_not_blamed_on_thinking(self):
        text = self._render(reasoning="", provider="antigravity",
                            model="gemini-4-hydrogen")
        assert "Gemini 不返回思维链" in text
        assert "思考模式" not in text

    def test_deepseek_missing_chain_keeps_the_old_wording(self):
        text = self._render(reasoning="", provider="deepseek",
                            model="deepseek-chat")
        assert "思考模式可能被关掉了" in text

    def test_missing_chain_on_unknown_provider_keeps_the_old_wording(self):
        """归属功能之前写的行不知道是谁答的，只能沿用旧文案。"""
        assert "思考模式可能被关掉了" in self._render(reasoning="")

    def test_present_chain_is_reproduced_verbatim(self):
        text = self._render(reasoning="第一步\n  第二步", provider="antigravity")
        assert "第一步\n  第二步" in text
