"""控制面板 API 契约测试。

事实来源是 ``docs/dashboard-api-contract.md`` 里的 ``json contract`` 代码块。
三道闸门，对应三种真实的坏法：

1. **404 漂移**：``app.js`` 里每个 ``fetch`` / ``EventSource`` 的路径都必须能
   在 Flask 路由表里匹配到。按路径 + 方法匹配，不 grep 源码——``/llbot-api/*``
   是 blueprint 注册的，grep ``main.py`` 会误报。
2. **静默漏登记**：路由表里的每条规则（含 blueprint）都必须写进契约，反向拦住
   “后端加了接口、前端不知道、契约也没写”。
3. **白屏漂移**：路由存在、字段改名时页面不报错只是空白。对契约里标记可探测的
   GET 接口实际发一次请求，断言顶层与关键嵌套字段的名字和类型。

改接口时先改契约，这个测试会跟着契约走，不需要改代码。
"""
from __future__ import annotations

import base64
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "dashboard-api-contract.md"
APP_JS = ROOT / "KirikoBot" / "static" / "js" / "app.js"

_CONTRACT_BLOCK = re.compile(r"```json contract\n(.*?)\n```", re.S)
_STRING = re.compile(r"""(['"])((?:\\.|(?!\1).)*)\1""")
_METHOD = re.compile(r"""method\s*:\s*['"](\w+)['"]""")

# 路径参数的探针样本；只用于 GET 探针，不写任何数据。
_SAMPLES = {
    "group_id": "123",
    "reminder_id": "1",
    "user_id": "123",
    "filename": "probe.png",
    "scope_type": "group",
    "scope_id": "123",
    "sub": "login-info",
}


# ── 契约文件 ────────────────────────────────────────────

@pytest.fixture(scope="module")
def contract():
    text = DOC.read_text(encoding="utf-8")
    match = _CONTRACT_BLOCK.search(text)
    assert match, "dashboard-api-contract.md 里找不到 ```json contract 代码块"
    data = json.loads(match.group(1))
    assert data.get("version") == 1
    return data


# ── Flask 应用 ─────────────────────────────────────────

@pytest.fixture(scope="module")
def flask_app():
    import main  # 与其他接口测试一致：导入 app，不启动 __main__

    main.app.config["TESTING"] = True
    return main.app


@pytest.fixture(scope="module")
def api_client(flask_app):
    """带面板 Basic Auth 的测试客户端，并屏蔽 LLBot 群名查询（避免真网络）。"""
    import dashboard_auth
    import main
    from config import Config

    original = main.llbot.get_group_info
    main.llbot.get_group_info = lambda gid: {"group_name": "测试群"}
    password = dashboard_auth._load_password()
    token = base64.b64encode(
        f"{Config.DASHBOARD_USER}:{password}".encode()
    ).decode()
    client = flask_app.test_client()
    client.environ_base["HTTP_AUTHORIZATION"] = f"Basic {token}"
    try:
        yield client
    finally:
        main.llbot.get_group_info = original


# ── 路径匹配 ────────────────────────────────────────────

def _rule_regex(rule: str) -> re.Pattern[str]:
    """Flask 规则 → 正则；区分 int / path / 默认转换器。"""
    out: list[str] = []
    pos = 0
    for match in re.finditer(r"<(?:(?P<conv>[^:<>]+):)?(?P<name>[^<>]+)>", rule):
        out.append(re.escape(rule[pos:match.start()]))
        conv = match.group("conv") or ""
        if conv == "int":
            out.append(r"\d+")
        elif conv == "path":
            out.append(r".+")
        else:
            out.append(r"[^/]+")
        pos = match.end()
    out.append(re.escape(rule[pos:]))
    return re.compile("^" + "".join(out) + "$")


def _pattern_regex(path: str) -> re.Pattern[str]:
    """契约路径（``{param}``）→ 正则。"""
    out: list[str] = []
    pos = 0
    for match in re.finditer(r"\{[^}]+\}", path):
        out.append(re.escape(path[pos:match.start()]))
        out.append(r"[^/]+")
        pos = match.end()
    out.append(re.escape(path[pos:]))
    return re.compile("^" + "".join(out) + "$")


def _routes(app) -> list[tuple[str, set[str]]]:
    routes: list[tuple[str, set[str]]] = []
    for rule in app.url_map.iter_rules():
        if rule.endpoint == "static":
            continue
        methods = {m for m in rule.methods if m not in ("HEAD", "OPTIONS")}
        routes.append((rule.rule, methods))
    return routes


def _resolve(routes, method: str, url: str) -> str | None:
    """把 URL 骨架匹配到路由；int 转换器用数字哨兵再试一次。"""
    candidates = [url]
    if "__X__" in url:
        candidates.append(url.replace("__X__", "1"))
    for candidate in candidates:
        for rule, methods in routes:
            if method not in methods:
                continue
            if _rule_regex(rule).match(candidate):
                return rule
    return None


# ── app.js URL 提取 ─────────────────────────────────────

def _balanced(text: str, start: int) -> tuple[str, int]:
    """从 ``(`` 开始取到配对的 ``)``，跳过字符串与模板字面量。"""
    assert text[start] == "("
    depth = 0
    i = start
    quote = ""
    escaped = False
    template = False
    template_depth = 0
    while i < len(text):
        ch = text[i]
        if template:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == "$" and i + 1 < len(text) and text[i + 1] == "{":
                template_depth += 1
                i += 2
                continue
            elif template_depth and ch == "}":
                template_depth -= 1
            elif ch == "`" and template_depth == 0:
                template = False
            i += 1
            continue
        if quote:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = ""
            i += 1
            continue
        if ch in "'\"":
            quote = ch
        elif ch == "`":
            template = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return text[start:i + 1], i
        i += 1
    raise AssertionError("app.js 里有没闭合的 fetch 调用")


def _top_level_comma(text: str) -> int:
    """第一个顶层逗号的位置；没有就返回 -1。"""
    depth = 0
    quote = ""
    escaped = False
    template = False
    i = 0
    while i < len(text):
        ch = text[i]
        if template:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == "`":
                template = False
            i += 1
            continue
        if quote:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = ""
            i += 1
            continue
        if ch in "'\"":
            quote = ch
        elif ch == "`":
            template = True
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == "," and depth == 0:
            return i
        i += 1
    return -1


def _template_to_pattern(body: str) -> str:
    """模板字面量内容：``${expr}`` → ``{}``。"""
    out: list[str] = []
    i = 0
    while i < len(body):
        if body[i] == "$" and i + 1 < len(body) and body[i + 1] == "{":
            depth = 1
            i += 2
            while i < len(body) and depth:
                if body[i] == "{":
                    depth += 1
                elif body[i] == "}":
                    depth -= 1
                i += 1
            out.append("{}")
            continue
        out.append(body[i])
        i += 1
    return "".join(out)


def _expr_to_url(expr: str) -> str | None:
    """把 fetch 的第一个参数（字面量 / 拼接 / 模板）归一化成路径骨架。"""
    expr = expr.strip()
    if not expr:
        return None
    if expr.startswith("`") and expr.endswith("`"):
        path = _template_to_pattern(expr[1:-1])
    else:
        chunks: list[str] = []
        i = 0
        while i < len(expr):
            ch = expr[i]
            if ch in "'\"":
                match = re.match(r"""(['"])((?:\\.|(?!\1).)*)\1""", expr[i:], re.S)
                if not match:
                    return None
                chunks.append(match.group(2))
                i += match.end()
            elif ch.isspace() or ch == "+":
                i += 1
            else:
                # 动态表达式（encodeURIComponent(...)、(cond ? ... : ...) 等）
                depth = 0
                j = i
                while j < len(expr):
                    c = expr[j]
                    if c in "'\"":
                        q = re.match(r"""(['"])((?:\\.|(?!\1).)*)\1""", expr[j:], re.S)
                        if not q:
                            return None
                        j += q.end()
                        continue
                    if c in "([{":
                        depth += 1
                    elif c in ")]}":
                        depth -= 1
                    elif c == "+" and depth == 0:
                        break
                    j += 1
                chunks.append("{}")
                i = j
        path = "".join(chunks)

    path = path.split("?", 1)[0].strip()
    if not path.startswith("/"):
        return None
    if path.startswith("/llbot-api") and path != "/llbot-api":
        # 代理规则吃多段路径
        return "/llbot-api/{}"
    # 路径里的 {} 用固定哨兵参与正则匹配
    return path.replace("{}", "__X__")


def _calls(js: str) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []
    for match in re.finditer(r"\bfetch\s*\(", js):
        full, _ = _balanced(js, match.end() - 1)
        inner = full[1:-1]
        comma = _top_level_comma(inner)
        first = inner if comma < 0 else inner[:comma]
        url = _expr_to_url(first)
        if not url:
            continue
        method_match = _METHOD.search(inner)
        method = (method_match.group(1) if method_match else "GET").upper()
        calls.append((method, url))
    for match in re.finditer(r"new\s+EventSource\s*\((.*?)\)", js):
        arg = match.group(1).strip()
        url = _expr_to_url(arg)
        if url:
            calls.append(("GET", url))
    return calls


# ── 闸门 1：app.js → 路由表 / 契约 ──────────────────────

def test_every_frontend_call_matches_a_route(contract, flask_app):
    routes = _routes(flask_app)
    known = {
        (item["method"].upper(), item["path"].replace("{}", "__X__"))
        for item in contract.get("known_drift", [])
    }
    failures: list[str] = []
    undocumented: list[str] = []
    for method, url in _calls(APP_JS.read_text(encoding="utf-8")):
        if (method, url) in known:
            continue
        if not _resolve(routes, method, url):
            failures.append(f"{method} {url}")
        covered = any(
            item["method"] in (method, "ANY")
            and _pattern_regex(item["path"]).match(url)
            for item in contract["endpoints"]
        ) or (url.startswith("/llbot-api/") and any(
            item["id"] == "llbot_proxy" for item in contract["endpoints"]
        ))
        if not covered:
            undocumented.append(f"{method} {url}")
    assert not failures, "app.js 调用了不存在的路由（404 漂移）：\n" + "\n".join(failures)
    assert not undocumented, "app.js 调用了未写进契约的接口：\n" + "\n".join(undocumented)


def test_known_drift_is_still_real(contract, flask_app):
    """已知漂移一旦被后端修好，测试会红，提醒把条目从契约里删掉。"""
    routes = _routes(flask_app)
    for item in contract.get("known_drift", []):
        url = item["path"].replace("{}", "123")
        assert _resolve(routes, item["method"].upper(), url) is None, (
            f"已知漂移 {item['method']} {item['path']} 已经能匹配到路由，"
            "请更新 docs/dashboard-api-contract.md 的 known_drift"
        )


# ── 闸门 2：路由表 → 契约（反向） ───────────────────────

def test_every_route_is_documented(contract, flask_app):
    documented = [
        (item["method"], re.sub(r"\{[^}]+\}", "{}", item["path"]))
        for item in contract["endpoints"]
    ]
    missing: list[str] = []
    for rule, methods in _routes(flask_app):
        canonical = re.sub(r"<(?:(?:[^:<>]+):)?[^<>]+>", "{}", rule)
        for method in methods:
            if not any(
                doc_method in (method, "ANY") and doc_path == canonical
                for doc_method, doc_path in documented
            ):
                missing.append(f"{method} {rule}")
    assert not missing, (
        "以下后端路由没有写进 docs/dashboard-api-contract.md，"
        "新增接口必须同时登记：\n" + "\n".join(sorted(set(missing)))
    )


# ── 闸门 3：字段名与类型 ────────────────────────────────

_EMPTY = object()
_MISSING = object()


def _lookup(data, key: str):
    """支持 ``a.b`` 与 ``records[].role`` 的取值。"""
    current = data
    for part in key.split("."):
        if part.endswith("[]"):
            name = part[:-2]
            if name:
                if not isinstance(current, dict) or name not in current:
                    return _MISSING
                current = current[name]
            if not isinstance(current, list):
                return _MISSING
            if not current:
                return _EMPTY
            current = current[0]
        else:
            if not isinstance(current, dict) or part not in current:
                return _MISSING
            current = current[part]
    return current


def _type_ok(value, spec: str) -> bool:
    nullable = spec.endswith("|null")
    base = spec[:-5] if nullable else spec
    if value is None:
        return nullable
    if base == "bool":
        return isinstance(value, bool)
    if base == "int":
        return isinstance(value, int) and not isinstance(value, bool)
    if base == "num":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if base == "str":
        return isinstance(value, str)
    if base == "list":
        return isinstance(value, list)
    if base == "dict":
        return isinstance(value, dict)
    raise AssertionError(f"契约里出现未知类型 {spec!r}")


def _probe_path(pattern: str) -> str | None:
    def replace(match: re.Match[str]) -> str:
        return _SAMPLES.get(match.group(0)[1:-1], "")

    path = re.sub(r"\{[^}]+\}", replace, pattern)
    return path if "{" not in path else None


@pytest.mark.parametrize("endpoint", ["__from_contract__"])
def test_response_fields_match_contract(endpoint, contract, api_client):
    """对每个标了 probe 的 GET 接口实打一次，比对字段名和类型。"""
    if endpoint == "__from_contract__":
        endpoints = [
            item for item in contract["endpoints"]
            if item.get("probe") and item["method"] == "GET"
        ]
    else:
        endpoints = [endpoint]

    failures: list[str] = []
    for item in endpoints:
        path = _probe_path(item["path"])
        assert path, f"契约探针路径无法实例化：{item['path']}"
        response = api_client.get(path)
        if response.status_code != 200:
            failures.append(f"{item['id']} GET {path} → HTTP {response.status_code}")
            continue
        data = response.get_json(silent=True)
        if not isinstance(data, dict):
            failures.append(f"{item['id']} GET {path} → 响应不是 JSON 对象")
            continue
        for key, spec in item.get("required", {}).items():
            value = _lookup(data, key)
            if value is _MISSING:
                failures.append(f"{item['id']} 缺字段 {key}（{spec}）")
            elif value is _EMPTY:
                continue  # 空列表无法校验元素结构
            elif not _type_ok(value, spec):
                failures.append(
                    f"{item['id']} 字段 {key} 类型不符："
                    f"期望 {spec}，实际 {type(value).__name__}"
                )
    assert not failures, "契约字段与真实响应不一致（页面会白屏/显示错值）：\n" + "\n".join(failures)


# ── 闸门 4：失败态 ──────────────────────────────────────

def test_error_responses_match_contract(contract, api_client):
    """坏请求必须带明确的 4xx 与 {ok:false, error:str}，前端 toast 才有话可说。"""
    failures: list[str] = []
    for probe in contract.get("error_probes", []):
        kwargs = {}
        if "body" in probe:
            kwargs["json"] = probe["body"]
        response = api_client.open(probe["path"], method=probe["method"], **kwargs)
        if response.status_code != probe["status"]:
            failures.append(
                f"{probe['id']} {probe['method']} {probe['path']} → "
                f"HTTP {response.status_code}，契约要求 {probe['status']}"
            )
            continue
        data = response.get_json(silent=True)
        if not isinstance(data, dict):
            failures.append(f"{probe['id']} 失败响应不是 JSON 对象")
            continue
        for key, spec in probe.get("required", {}).items():
            value = _lookup(data, key)
            if value is _MISSING:
                failures.append(f"{probe['id']} 失败响应缺字段 {key}（{spec}）")
            elif not _type_ok(value, spec):
                failures.append(
                    f"{probe['id']} 失败响应字段 {key} 类型不符："
                    f"期望 {spec}，实际 {type(value).__name__}"
                )
    assert not failures, "失败态与契约不一致：\n" + "\n".join(failures)


# ── 闸门 5：可选字段必须有空值守卫 ──────────────────────

_GUARD = r"(?:{leaf}\s*(?:!=|!==)\s*null|{leaf}\s*\?\.|\?\?\s*)"
_CALL = r"\.{}\s*\.(?:toFixed|toLocaleString|toUpperCase|toLowerCase|trim|slice|split|map|push)\s*\("


def test_optional_fields_are_null_guarded(contract):
    """可选字段后端可能整个删掉：`undefined.toFixed()` 抛 TypeError，整页白屏。

    `optional_fields` 登记的字段，在 `app.js` 里调用方法时必须先 `!= null` 守卫
    （或用 `?.` 可选链）。少了守卫不是显示空白，是整张卡片炸掉。
    """
    js = APP_JS.read_text(encoding="utf-8")
    failures: list[str] = []
    for item in contract.get("optional_fields", []):
        leaf = item["field"]
        guarded = re.compile(_GUARD.format(leaf=re.escape(leaf)))
        typed_call = re.compile(_CALL.format(re.escape(leaf)))
        for lineno, line in enumerate(js.splitlines(), 1):
            if not typed_call.search(line):
                continue
            if guarded.search(line):
                continue
            failures.append(
                f"app.js:{lineno} 直接对可选字段 {leaf} 调用方法，没有 `!= null` 守卫"
            )
    assert not failures, (
        "可选字段缺空值守卫（后端删字段后整页白屏）：\n" + "\n".join(failures)
    )


def test_optional_fields_are_not_required(contract):
    """同一个字段不能既在 required 里、又在 optional_fields 里。"""
    conflicts: list[str] = []
    for item in contract.get("optional_fields", []):
        for path in item.get("paths", []):
            for endpoint in contract["endpoints"]:
                if path in endpoint.get("required", {}):
                    conflicts.append(f"{endpoint['id']} 的 {path}")
    assert not conflicts, "字段同时在必填与可选里，契约自相矛盾：\n" + "\n".join(conflicts)
