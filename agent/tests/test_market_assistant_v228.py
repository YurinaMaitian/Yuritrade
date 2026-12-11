"""v228：web_auth 鉴权语义（本地放行/远程 403/有 key 验 key/写跨站预检）。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from market_assistant import web_auth


def _req(method="GET", host="127.0.0.1:8899", client="127.0.0.1",
         origin=None, headers=None):
    from starlette.requests import Request
    h = headers or {}
    if origin:
        h["origin"] = origin
    scope = {"type": "http", "method": method, "headers": [
        (k.lower().encode(), v.encode()) for k, v in h.items()],
        "client": (client, 0), "server": (host.split(":")[0], 8899)}
    return Request(scope)


def _cred(token):
    return HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)


@pytest.fixture(autouse=True)
def _no_key(monkeypatch):
    monkeypatch.delenv("API_AUTH_KEY", raising=False)


async def _run(coro):
    return await coro


def test_local_allowed_without_key():
    import asyncio
    asyncio.run(web_auth.require_local_or_auth(_req(), None))


def test_remote_rejected_without_key():
    import asyncio
    with pytest.raises(HTTPException) as e:
        asyncio.run(web_auth.require_local_or_auth(_req(client="8.8.8.8"), None))
    assert e.value.status_code == 403


def test_with_key_wrong_token_401(monkeypatch):
    monkeypatch.setenv("API_AUTH_KEY", "secret")
    import asyncio
    with pytest.raises(HTTPException) as e:
        asyncio.run(web_auth.require_settings_write_auth(
            _req(method="POST"), _cred("wrong")))
    assert e.value.status_code == 401


def test_with_key_right_token_passes(monkeypatch):
    monkeypatch.setenv("API_AUTH_KEY", "secret")
    import asyncio
    asyncio.run(web_auth.require_settings_write_auth(
        _req(method="POST"), _cred("secret")))


def test_write_cross_site_blocked(monkeypatch):
    monkeypatch.setenv("API_AUTH_KEY", "secret")
    import asyncio
    with pytest.raises(HTTPException) as e:
        asyncio.run(web_auth.require_settings_write_auth(
            _req(method="POST", origin="https://evil.example.com",
                 headers={"host": "127.0.0.1:8899"}),
            _cred("secret")))
    assert e.value.status_code == 403
