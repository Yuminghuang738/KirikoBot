"""出站代理：只有 Google 生成式 API 走代理，其余一律直连。

以前靠 compose 里的全局 `HTTPS_PROXY` + 静态 `NO_PROXY` 白名单。白名单原理上
列不全——机器人会抓**用户运行时发来的任意图片 URL**（群里贴的图可能来自任何
CDN），那些请求会被一起送出境，vision 变慢甚至失败。而且环境变量只在容器创建
时读一次，改它必须重建容器，重建会丢掉临时装的依赖。

现在按目标 host 决定，谁的请求谁显式传 `proxies=`，并且**关掉 `trust_env`**：
`requests` 默认会把环境里的 `HTTPS_PROXY` 合并进每个请求（`proxies or {}` 之后
再 `setdefault`），只传 `proxies=None` 是关不掉的。代理只由这里的判断决定。
"""
from __future__ import annotations

from urllib.parse import urlparse

import requests

from config import Config

# 只有 Google 生成式 API 需要出境。`*.googleapis.com` 一并算上，免得以后换个
# 子域又静默绕到境外节点。
_GOOGLE_SUFFIX = ".googleapis.com"
_GOOGLE_EXACT = frozenset({"googleapis.com"})


def for_url(url: str) -> dict[str, str] | None:
    """这条 URL 该用哪个代理；`None` = 直连。

    返回值直接交给 `requests` 的 `proxies=`。`AI_PROXY` 为空串时连 Google 也
    直连——自建环境没有代理服务，硬塞一个地址只会让每次调用先等连接失败。
    """
    parsed = urlparse(str(url or ""))
    host = (parsed.hostname or "").lower()
    if not host:
        return None
    if host not in _GOOGLE_EXACT and not host.endswith(_GOOGLE_SUFFIX):
        return None
    proxy = (getattr(Config, "AI_PROXY", "") or "").strip()
    if not proxy:
        return None
    return {parsed.scheme or "https": proxy}


def session() -> requests.Session:
    """不读环境变量的 session。

    `trust_env=False` 是这套代码的关键：只要它为 True，环境里残留的
    `HTTPS_PROXY` 就会盖到每一个请求上，`proxies=` 里没写的 scheme 也会被
    `setdefault` 塞进去。
    """
    new = requests.Session()
    new.trust_env = False
    return new


def post(url: str, **kwargs):
    """直连/按 host 决定代理的 POST，不读环境变量。"""
    with session() as http:
        return http.post(url, proxies=for_url(url), **kwargs)


def get(url: str, **kwargs):
    """GET（用户发来的图片等）：按 host 决定代理，不读环境变量。

    不用 `with session()`：调用方常常带 `stream=True` 在返回之后才读 body，
    提前关掉 session 会把连接一起关掉。
    """
    return session().get(url, proxies=for_url(url), **kwargs)
