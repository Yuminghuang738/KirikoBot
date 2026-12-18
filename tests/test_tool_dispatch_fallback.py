"""模型调了「没挂上去的工具」时，这一轮也必须有话发出。

回归的是 main.py 里的一段真实沉默：`handler = ROUTES.get(fn)` 取不到就
`continue`——不记日志、不回 tool_result；更糟的是 `handled = bool(tool_calls)`
因此仍为真，把后面「绝不让回复为空」的兜底填充也一起跳过。于是当这一轮唯一
的工具调用被过滤掉时，用户什么都收不到（不是报错，是沉默）。

过滤本来就会发生（功能开关会摘工具），能力层让 `check_balance` 这类工具在
不支持的后端上被摘掉之后更容易踩到。
"""
from __future__ import annotations

import main


class _FakeIncoming:
    raw: dict = {}
    msg_type = "group"
    user_id = "u1"
    user_name = "小明"
    group_id = "g1"
    text = "帮我看看余额"
    is_at_bot = True
    has_images = False
    image_urls: list = []
    reply = None
    message_id = 1
    message_seq = 2


class _FakeRobot:
    msg_type = "group"
    group_id = "g1"
    group_name = "测试群"
    user_id = "u1"
    user_name = "小明"
    user_role = "member"
    msg = "帮我看看余额"
    at_judgement = True
    incoming = _FakeIncoming()

    def __init__(self) -> None:
        self.sent: list[str] = []

    def reply_chunked(self, text: str) -> None:
        self.sent.append(text)

    def reply(self, text: str) -> None:
        self.sent.append(text)


class _FakeAi:
    """只模拟「模型调了一个不在 ROUTES 里的工具」这一种回合。"""

    def __init__(self, tool_name: str, follow_up_text: str, *args, **kwargs) -> None:
        self.ai_message = {
            "tool_calls": [{
                "id": "call_1",
                "type": "function",
                "function": {"name": tool_name, "arguments": "{}"},
            }],
        }
        self.ai_text = ""
        self.reasoning_content = ""
        self.handled_summary = ""
        self.group_id = ""
        self.tool_results: list[tuple[str, str]] = []
        self.follow_up_called = False
        self._follow_up_text = follow_up_text
        self.tool_calls_seen: list = []

    def ai_request(self) -> None:
        """请求本身由测试直接摆好（ai_message 里就是一个不在 ROUTES 的工具）。"""

    def add_tool_result(self, tool_call_id: str, content: str) -> None:
        self.tool_results.append((tool_call_id, content))

    def follow_up_request(self, tool_calls) -> None:
        self.follow_up_called = True
        self.tool_calls_seen = list(tool_calls)
        self.ai_text = self._follow_up_text


def _install(monkeypatch, tool_name: str, follow_up_text: str):
    from llbot_client import IncomingMessage, ReplyInfo  # noqa: F401  (module import side effects)

    made: dict[str, _FakeAi] = {}

    def factory(*args, **kwargs):
        ai = _FakeAi(tool_name, follow_up_text)
        made["ai"] = ai
        return ai

    robot = _FakeRobot()
    saved: list[dict] = []

    monkeypatch.setattr(main, "AiServer", factory)
    monkeypatch.setattr(main, "_seed_group", lambda gid: None)
    monkeypatch.setattr(main, "_run_ai_judge", lambda r: None)
    monkeypatch.setattr(main, "_trigger_profile_update", lambda r, d=None: None)
    monkeypatch.setattr(main, "_save_turn", lambda *a, **k: saved.append({"args": a, "kwargs": k}))
    return robot, made, saved


def test_unknown_tool_still_answers_via_tool_result(monkeypatch):
    """唯一那次调用不在 ROUTES 里：要回一条 tool_result，并且用户收到话。"""
    robot, made, saved = _install(monkeypatch, "check_balance_unsupported", "你的余额我查不了，API 那边没开这个功能~")

    main.main_logic(robot)

    ai = made["ai"]
    assert ai.follow_up_called, "回调随访，否则模型没机会用文字收尾"
    assert [tc["id"] for tc in ai.tool_calls_seen] == ["call_1"], "随访必须带上这次调用，协议才对得上"
    assert ai.tool_results, "不能静默丢掉调用，要回一条 tool_result"
    tool_call_id, reason = ai.tool_results[0]
    assert tool_call_id == "call_1"
    assert "check_balance_unsupported" in reason and "不可用" in reason

    assert robot.sent, "用户必须收到东西"
    assert "余额" in robot.sent[0]
    assert saved and saved[0]["kwargs"].get("handled") is False, "没人真执行过工具，不该算已回应"


def test_unknown_tool_still_answers_when_follow_up_is_empty(monkeypatch):
    """随访也返回空时，兜底填充必须照常发——这正是以前被 `handled` 跳过的那条路。"""
    robot, made, _saved = _install(monkeypatch, "check_balance_unsupported", "")

    main.main_logic(robot)

    assert made["ai"].follow_up_called
    assert robot.sent, "随访为空也不能让用户什么都收不到"
    assert robot.sent[0].strip(), "兜底文案不能是空字符串"


def test_known_tool_still_counts_as_handled(monkeypatch):
    """正常工具不受影响：执行过的回合仍然算「已回应」，不该被兜底插话。"""
    robot, made, saved = _install(monkeypatch, "read_context", "")
    called: list[str] = []

    def fake_read_context(r, ai):
        called.append("read_context")
        ai.tool_result_text = "刚才大家在聊晚饭"

    # read_context 不是自回工具：执行完要进 follow-up，让模型基于结果说话
    monkeypatch.setitem(main.ROUTES, "read_context", fake_read_context)

    main.main_logic(robot)

    assert called == ["read_context"]
    ai = made["ai"]
    assert ai.tool_results == [("call_1", "刚才大家在聊晚饭")]
    assert saved and saved[0]["kwargs"].get("handled") is True
