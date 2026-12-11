"""web_auth.py — 自有 Web 鉴权依赖（v228，仓库独立化）。

从 Vibe agent/src/api/security.py 抽出的两个依赖的**可观测语义等价**实现
（v228 迁移时已通读上游源码确认行为基准）：
- require_local_or_auth：配了 API_AUTH_KEY → 必须 Bearer 匹配（401）；
  未配 → 仅本地回环放行（远程 403）
- require_settings_write_auth：写方法先做跨站预检（Origin/Referer 同站），
  其余同上
独立化后不再 import 上游 security.py。
"""

from __future__ import annotations

import hmac
import ipaddress
import os
from typing import Optional
from urllib.parse import urlparse

from fastapi import HTTPException, Request, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

_security = HTTPBearer(auto_error=False)
_SAFE_BROWSER_METHODS = {"GET", "HEAD", "OPTIONS"}


def _configured_api_key() -> str:
    return (os.environ.get("API_AUTH_KEY") or "").strip()


def _is_local_client(request: Request) -> bool:
    host = (request.client.host if request.client else "") or ""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def _reject_cross_site_browser_request(request: Request) -> None:
    """非安全方法的同源预检（防 CSRF；无 Origin/Referer 视为非浏览器客户端放行）。"""
    origin = request.headers.get("origin") or request.headers.get("referer") or ""
    if not origin:
        return
    if urlparse(origin).netloc != (request.headers.get("host") or ""):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Cross-site request blocked")


async def require_auth(request: Request,
                       cred: Optional[HTTPAuthorizationCredentials]) -> None:
    api_key = _configured_api_key()
    if not api_key:
        if _is_local_client(request):
            return
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="API_AUTH_KEY or local loopback client required")
    token = (cred.credentials if cred and cred.credentials else "") or ""
    if not token or not hmac.compare_digest(token, api_key):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="Invalid or missing API key")


async def require_local_or_auth(
    request: Request,
    cred: Optional[HTTPAuthorizationCredentials] = Security(_security),
) -> None:
    """读路径鉴权：有 key 验 key，无 key 仅本地。"""
    if _configured_api_key():
        await require_auth(request, cred)
        return
    if not _is_local_client(request):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Settings access requires API_AUTH_KEY or a local loopback client")


async def require_settings_write_auth(
    request: Request,
    cred: Optional[HTTPAuthorizationCredentials] = Security(_security),
) -> None:
    """写路径鉴权：跨站预检 + 有 key 验 key，无 key 仅本地。"""
    if request.method.upper() not in _SAFE_BROWSER_METHODS:
        _reject_cross_site_browser_request(request)
    await require_local_or_auth(request, cred)
