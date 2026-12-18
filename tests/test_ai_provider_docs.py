"""文档里的验收命令必须真能跑。

`docs/` 不在 deploy 白名单里，写错了没有任何线上行为会提醒你——F2 那个
`created_at`（实际列名 `timestamp`）靠三轮人眼审查才抓到。这里把它变成断言：
把文档 §4 第 3 步那段 SQL 抽出来，在真实的 `ai_calls` schema 上执行一遍。
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

DOC = Path(__file__).resolve().parents[1] / "docs" / "ai-provider-switch.md"


def _doc_text() -> str:
    return DOC.read_text(encoding="utf-8")


def _verification_sql() -> str:
    """抽 §4 第 3 步 `python3 -c` 里 `c.execute('''…''')` 的那段 SQL。"""
    match = re.search(r"for row in c\.execute\('''(.*?)'''\)", _doc_text(), re.S)
    assert match, "文档里的核对 SQL 取不到（格式变了就同步改这条测试）"
    return " ".join(match.group(1).split())


def test_doc_verification_sql_runs_on_the_real_schema(db_file):
    """列名/表名写错就直接红，不用等人踩。"""
    sql = _verification_sql()
    with sqlite3.connect(db_file) as conn:
        rows = conn.execute(sql).fetchall()
    assert rows == []


def test_doc_verification_sql_uses_local_time_window():
    """`timestamp` 存的是本地时间，窗口不带 localtime 会差 8 小时。"""
    sql = _verification_sql()
    assert "timestamp" in sql
    assert "created_at" not in sql
    assert "'localtime'" in sql


def test_doc_does_not_tell_people_to_use_a_missing_binary():
    """容器里没有 sqlite3 可执行文件，只能用 python3 的 sqlite3 模块。"""
    text = _doc_text()
    assert "docker exec kirikobot sqlite3" not in text
    assert "docker exec kirikobot python3 -c" in text


def test_doc_query_ignores_rows_older_than_ten_minutes(db_file):
    """锁住时区：2.5 小时前的行不能出现在「最近十分钟」里。

    只断言列名存在的话，`localtime` 丢了也照样绿——切完之后看到一条旧的
    deepseek 行，会以为「没切过去」，其实是 UTC 窗口把 8 小时都算成了刚刚。
    """
    sql = _verification_sql()
    with sqlite3.connect(db_file) as conn:
        conn.execute(
            "insert into ai_calls(timestamp, source, kind, model, provider) "
            "values (datetime('now','localtime'), 'chat', 'chat', "
            "'gemini-4-hydrogen', 'antigravity')"
        )
        conn.execute(
            "insert into ai_calls(timestamp, source, kind, model, provider) "
            "values (datetime('now','localtime','-150 minutes'), 'chat', 'chat', "
            "'deepseek-flash', 'deepseek')"
        )
        rows = conn.execute(sql).fetchall()
    assert rows == [("antigravity", "gemini-4-hydrogen", 1)]


def test_doc_query_still_works_after_migrating_an_old_table(tmp_path):
    """老库（ai_calls 没有 provider 列）跑一次迁移后，文档 SQL 仍要能跑。"""
    from database_manager import DatabaseManager

    path = str(tmp_path / "old.db")
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE ai_calls(id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "timestamp DATETIME DEFAULT (datetime('now','localtime')), "
            "source TEXT DEFAULT '', kind TEXT DEFAULT 'chat', model TEXT DEFAULT '', "
            "group_id TEXT DEFAULT '', prompt_tokens INTEGER DEFAULT 0, "
            "completion_tokens INTEGER DEFAULT 0, reasoning_tokens INTEGER DEFAULT 0, "
            "cache_hit_tokens INTEGER DEFAULT 0, cache_miss_tokens INTEGER DEFAULT 0, "
            "output_tokens INTEGER DEFAULT 0, latency_ms REAL DEFAULT 0, "
            "success INTEGER DEFAULT 1, error TEXT DEFAULT '')"
        )
    DatabaseManager(path)   # 触发 ALTER：补 provider 等新列
    with sqlite3.connect(path) as conn:
        conn.execute(_verification_sql()).fetchall()
