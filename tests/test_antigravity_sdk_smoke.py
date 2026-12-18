"""真 SDK 形状冒烟：只在装了 google-antigravity 的环境里跑。

`tests/test_antigravity_provider.py` 全部用假 SDK，CI 里不装真包，所以 SDK
字段改名（`CapabilitiesConfig` / `ToolWithSchema` / `ModelTarget`…）CI 拦不住。
这个文件在装了真包时补上那一层：真导入、真构造配置、真解析内置工具集合，
但不发任何模型调用、不要 key。

没装包时整份 skip（CI 现状），本地或部署前的机器上会真正执行。
"""
from __future__ import annotations

import pytest

pytest.importorskip("google.antigravity")

import antigravity_provider as ag  # noqa: E402
from config import Config  # noqa: E402


def test_build_config_with_real_sdk(monkeypatch):
    monkeypatch.setattr(Config, "GEMINI_API_KEY", "test-key", raising=False)
    monkeypatch.setattr(Config, "AI_PROVIDER", "antigravity", raising=False)

    sdk = ag._load_sdk()
    assert sdk is not None, "装了真包却导入失败，说明 API 形状变了"

    def tarot(target_name: str = "") -> str:
        """抽一张塔罗牌。"""
        return "愚者"

    wrapped = sdk["ToolWithSchema"](tarot, {
        "type": "object",
        "properties": {"target_name": {"type": "string", "enum": ["小明"]}},
        "required": [],
    })
    cfg = ag._build_config(sdk, system_text="测试", tools=[wrapped], thinking=True)

    from google.antigravity.connections.connection import resolve_active_tools

    # 内置工具必须一个都不剩；这是「不许它自己动文件/跑命令」的唯一硬保证。
    assert resolve_active_tools(cfg.capabilities) == set()
    assert cfg.workspaces == [ag._WORKSPACE_DIR]
    assert cfg.save_dir == ag._SAVE_DIR
    assert cfg.app_data_dir == ag._APP_DATA_DIR
    assert cfg.models and cfg.models[0].name == Config.ANTIGRAVITY_MODEL

    # 我们的 schema 原样下发，枚举不能被 inspect 重新生成丢掉。
    from google.antigravity.connections.local.interactions_config_converter import (
        callable_to_function_tool_dict,
    )
    decl = callable_to_function_tool_dict(wrapped)
    assert decl["name"] == "tarot"
    assert decl["parameters"]["properties"]["target_name"]["enum"] == ["小明"]
