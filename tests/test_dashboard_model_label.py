"""模型标签：``/api/history`` 的 ``provider`` / ``model`` 只做短名展示。

三条底线，对应三种真实的坏法：

1. 契约里必须标成 **optional**——老数据没有这两个字段，标 required 会让
   ``test_response_fields_match_contract`` 在 Ren 只加了新数据之后误红。
2. 空值必须**不渲染**：缺字段、空串、非字符串都不能变成 ``undefined`` /
   ``[object Object]`` / 占位符。
3. 这两个字段是**字符串**，不许参与任何数值运算（``toFixed`` / ``parseInt`` /
   ``Number()``）。`cost_usd` 那次白屏就是 ``undefined.toFixed`` 写出来的，
   同一种错不该换字段再来一遍。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "dashboard-api-contract.md"
APP_JS = ROOT / "KirikoBot" / "static" / "js" / "app.js"
APP_CSS = ROOT / "KirikoBot" / "static" / "css" / "app.css"


@pytest.fixture(scope="module")
def contract() -> dict:
    text = DOC.read_text(encoding="utf-8")
    match = re.search(r"```json contract\n(.*?)\n```", text, re.S)
    assert match, "契约里找不到 json contract 代码块"
    return json.loads(match.group(1))


def _chat_block() -> str:
    src = APP_JS.read_text(encoding="utf-8")
    start = src.index("async function chatHTML(")
    end = src.index("// ── Profiles ──", start)
    return src[start:end]


def test_provider_and_model_are_optional_in_contract(contract):
    item = next(e for e in contract["endpoints"] if e["id"] == "history")
    optional = item.get("optional", {})
    required = item.get("required", {})
    for key in ("records[].provider", "records[].model"):
        assert key not in required, f"{key} 老数据可能没有，不能算 required"
        assert optional.get(key) == "str", f"{key} 应登记为 optional 字符串"


def test_label_is_rendered_as_small_tag_with_full_name_in_title():
    chat = _chat_block()
    assert "modelShortLabel(x.provider,x.model)" in chat, "助手回复没有走短名映射"
    assert 'class="tag mdl"' in chat, "模型标签应是小标签（tag mdl）"
    assert 'title="${esc(modelFull)}"' in chat, "完整模型名必须进 title 供悬停查看"
    assert "modelLabel?" in chat, "空值必须整个不渲染，不能留占位"


def test_empty_values_are_not_rendered():
    js = APP_JS.read_text(encoding="utf-8")
    helper = js[js.index("function modelShortLabel("): js.index("async function chatHTML(")]
    # 只接受字符串：对象/数字/undefined 一律当空
    assert "typeof provider==='string'" in helper
    assert "typeof model==='string'" in helper
    # 兜底必须是空串：拿到空 provider 时返回 ''，调用方据此不渲染
    assert re.search(r"return p\?[^:]+:\s*''", helper), "空 provider 时没有回退到空串"


def test_no_numeric_math_on_model_fields():
    js = APP_JS.read_text(encoding="utf-8")
    forbidden = (
        "model.toFixed", "provider.toFixed",
        "parseInt(model", "parseFloat(model",
        "parseInt(provider", "parseFloat(provider",
        "Number(model", "Number(provider",
        "model * ", " * model", "model + ", " + model",
    )
    offenders = [f for f in forbidden if f in js]
    assert not offenders, f"model/provider 被当成数字用了：{offenders}"


def test_model_tag_style_is_subtle():
    css = APP_CSS.read_text(encoding="utf-8")
    assert ".tag.mdl" in css, "缺少模型标签样式"
    rule = css[css.index(".tag.mdl"):]
    rule = rule[: rule.index("}")]
    assert "var(--card-2)" in rule and "var(--muted)" in rule, "模型标签应比角色标签更淡"
