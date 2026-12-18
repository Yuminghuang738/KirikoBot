"""前端静态回归：好感度页已并入画像、超级大脑（R20）前端已移除。"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "KirikoBot"


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_affection_page_is_gone_from_nav_and_router():
    html = _read("templates/dashboard.html")
    js = _read("static/js/app.js")
    assert 'data-page="affection"' not in html, "导航里不能再有好感度入口"
    assert "affectionHTML" not in js
    assert "bindAffection" not in js
    assert "loadPage('affection')" not in js


def test_old_affection_bookmark_redirects_to_profiles():
    js = _read("static/js/app.js")
    assert "location.hash==='#affection'" in js
    assert "loadPage('profiles')" in js


def test_dsh_entry_and_task_panel_are_gone():
    """R20 前端：导航入口、任务面板、DSH 接口调用全部不再出现。

    后端 `/api/dsh/*` 这轮不动（Ren 的 PR 单独删），所以这里只断言前端资产，
    不碰路由表——否则会把「接口还在」误判成回归。
    """
    html = _read("templates/dashboard.html")
    js = _read("static/js/app.js")
    css = _read("static/css/app.css")

    assert 'data-page="dsh"' not in html, "导航里不能再有超级大脑入口"
    for word in ("超级大脑", "DeepSeek Harness"):
        assert word not in html, f"dashboard.html 仍出现 {word}"
        assert word not in js, f"app.js 仍出现 {word}"
    for fn in ("dshHTML", "bindDSH", "loadDshTasks", "DshTaskFilters", "dshFmtMs"):
        assert fn not in js, f"app.js 仍保留 {fn}()"
    assert "/api/dsh/" not in js, "前端不能再调用 DSH 接口（接口仍在，等后端删）"
    for cls in (".dsh-task", ".dsh-badge"):
        assert cls not in css, f"app.css 仍保留 {cls} 样式"
    assert "location.hash==='#dsh'" in js, "旧书签 #dsh 必须落回总览，不能留空页"
