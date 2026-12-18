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


# ── 对比度：标签再淡也要能看清 ──────────────────────────

def _theme_block(css: str, selector: str) -> str:
    start = css.index(selector)
    return css[start: css.index("}", start)]


def _var(block: str, name: str) -> str:
    match = re.search(rf"--{name}:\s*(#[0-9a-fA-F]{{6}})", block)
    assert match, f"缺 --{name}"
    return match.group(1)


def _relative_luminance(hex_color: str) -> float:
    raw = hex_color.lstrip("#")
    channels = [int(raw[i:i + 2], 16) / 255 for i in (0, 2, 4)]

    def linear(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (linear(c) for c in channels)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(fg: str, bg: str) -> float:
    a, b = _relative_luminance(fg), _relative_luminance(bg)
    high, low = max(a, b), min(a, b)
    return (high + 0.05) / (low + 0.05)


def test_model_tag_uses_dedicated_theme_variable():
    css = APP_CSS.read_text(encoding="utf-8")
    rule = css[css.index(".tag.mdl"):]
    rule = rule[: rule.index("}")]
    assert "var(--tag-mdl-ink)" in rule, "标签颜色必须走专用变量，才能按主题分别保证对比度"
    assert "var(--card-2)" in rule


@pytest.mark.parametrize(
    "selector",
    [":root", 'body[data-theme="dark"]'],
)
def test_model_tag_contrast_meets_wcag_aa(selector):
    """`.tag.mdl` 是 11px 小字，WCAG AA 要求 ≥4.5:1。

    浅色主题最初直接用 `--muted` 只有 4.09:1，据此单独调了 `--tag-mdl-ink`；
    这条断言把这个决定钉住，以后谁再改主题色都要过闸。
    """
    css = APP_CSS.read_text(encoding="utf-8")
    block = _theme_block(css, selector)
    ink = _var(block, "tag-mdl-ink")
    card2 = _var(block, "card-2")
    ratio = _contrast(ink, card2)
    assert ratio >= 4.5, f"{selector} 的模型标签对比度只有 {ratio:.2f}:1（要求 ≥4.5）"
