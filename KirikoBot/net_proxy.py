"""AI 调用的出站代理（`AI_PROXY`）。

只有一个场景需要它：OpenAI 兼容路径的端点落在 Google
（`generativelanguage.googleapis.com`）。线上容器没有公网出口，到 Google 必须
过 compose 里的 `proxy` 服务；DeepSeek 是直连的。

所以规则只有一条：**只有 Google 的端点走 `AI_PROXY`，其余一律直连。**
把 DeepSeek 也塞进代理，等于让「切换失败时唯一的兜底」跟着代理一起挂——
代理一抖，Gemini 连不上，回落目标也连不上，机器人整体失声。

`AI_PROXY` 留空（默认）= 谁都不走代理，行为和加这个变量之前完全一致。

地址写法：容器里用 compose 服务名 `http://proxy:7890`。宿主机网关地址
（`172.18.0.1:7890`）从机器人容器里实测不通，写进去只会得到「配好了但连不上
Google」，而 DeepSeek 一切正常——这种失败很难在日志里看出来。
"""
from __future__ import annotations

from urllib.parse import urlparse

from config import Config

# generativelanguage.googleapis.com = AI Studio / Gemini 的 OpenAI 兼容口；
# *.googleapis.com = 区域端点（Vertex 等）。
_GOOGLE_HOSTS = ("generativelanguage.googleapis.com",)
_GOOGLE_SUFFIX = ".googleapis.com"


def proxies_for(url: str) -> dict[str, str] | None:
    """这条请求该走代理就返回 requests 的 proxies 字典，否则 None（直连）。"""
    proxy = str(getattr(Config, "AI_PROXY", "") or "").strip()
    if not proxy:
        return None
    host = (urlparse(url or "").hostname or "").lower()
    if host in _GOOGLE_HOSTS or host.endswith(_GOOGLE_SUFFIX):
        # http / https 都给：调用方换了 scheme 时不会静默退回直连。
        return {"http": proxy, "https": proxy}
    return None


def request_kwargs(url: str) -> dict[str, dict[str, str]]:
    """展开成 `requests.post(..., **request_kwargs(url))` 的形式。

    不需要代理时返回空字典——不往请求里塞 `proxies=None`，这样既不影响现有
    调用方，也不会让「环境里没配代理」和「配了个空串」两种状态产生行为差异。
    """
    proxies = proxies_for(url)
    return {"proxies": proxies} if proxies else {}
