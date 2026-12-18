"""哪些出站请求该走代理：只有 Google 生成式 API。

以前靠在 compose 里设全局 `HTTPS_PROXY` + 一个静态 `NO_PROXY` 白名单。白名单
原理上列不全——机器人会抓**用户运行时发来的任意图片 URL**（群里贴的图可能来自
任何 CDN），那些请求会被一起送出境，vision 变慢甚至失败。

现在改成按目标 host 决定，谁的请求谁显式传 `proxies=`，其余一律直连。**不读
`HTTPS_PROXY` / `HTTP_PROXY` 环境变量**——那正是要摆脱的东西。
"""
from __future__ import annotations

from urllib.parse import urlparse

from config import Config

# 只有 Google 生成式 API 需要出境；`*.googleapis.com` 一并算上，免得以后换个
# 子域（例如 generativelanguage 的分区端点）又静默绕到境外节点。
_GOOGLE_SUFFIX = ".googleapis.com"
_GOOGLE_EXACT = {"googleapis.com", "generativelanguage.googleapis.com"}


def for_url(url: str) -> dict[str, str] | None:
    """这条 URL 该用哪个代理；`None` = 直连（`requests` 的默认行为）。

    返回值直接交给 `requests` 的 `proxies=`。`AI_PROXY` 为空串时连 Google 也
    直连——自建环境没有代理服务，硬塞一个 `http://proxy:7890` 只会让每次调用
    先等连接失败。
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
