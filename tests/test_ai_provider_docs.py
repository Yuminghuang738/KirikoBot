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
