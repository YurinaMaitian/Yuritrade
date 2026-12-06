"""QQ 发送适配：把 market_assistant Dispatcher 的同步 sender 接到 Vibe QQ 通道。

用法（生产接线点，在 api 进程或独立 worker 启动时调用一次）：
    from src.market_assistant.notifications.qq_sender import attach_qq_sender
    attach_qq_sender(dispatcher, qq_channel_instance)
其中 qq_channel_instance 是 Vibe channels 体系里已登录的 QQ 通道对象
（具备 async send_text(chat_id, content) 或同等能力）。找不到实例时
sender 返回 False，outbox 按退避重试，不丢消息（OPS-002）。

沙盒/测试用 fake sender 注入，不依赖 botpy。
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any, Callable, Optional


class _LoopThread:
    """独立事件循环线程：同步 sender 里安全地跑 async QQ 发送。"""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self._t = threading.Thread(target=self.loop.run_forever,
                                 daemon=True, name="ma-qq-loop")
        self._t.start()

    def run(self, coro) -> Any:
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)
        return fut.result(timeout=30)


_loop_thread: Optional[_LoopThread] = None


def _get_loop() -> _LoopThread:
    global _loop_thread
    if _loop_thread is None:
        _loop_thread = _LoopThread()
    return _loop_thread


def make_qq_sender(channel: Any, chat_id: str,
                   send_method: str = "send_text") -> Callable[[str, str], bool]:
    """包装 Vibe QQ 通道实例为 Dispatcher 需要的同步 sender。

    channel: 具备 async 发送方法的对象（Vibe QQChannel 或 fake）。
    send_method: 通道上的方法名，签名 (chat_id, content) 或 (content)。
    """
    def sender(title: str, body: str) -> bool:
        content = f"{title}\n{body}" if body else title
        fn = getattr(channel, send_method, None)
        if fn is None:
            return False
        try:
            import inspect as _inspect
            if _inspect.iscoroutinefunction(fn):
                lt = _get_loop()
                if "chat_id" in _inspect.signature(fn).parameters:
                    lt.run(fn(chat_id, content))
                else:
                    lt.run(fn(content))
            else:
                try:
                    fn(chat_id, content)
                except TypeError:
                    fn(content)
            return True
        except Exception:
            return False
    return sender


def attach_qq_sender(dispatcher, channel: Any, chat_id: str) -> None:
    """给 Dispatcher 注册 qq 通道（生产接线点）。"""
    dispatcher.senders["qq"] = make_qq_sender(channel, chat_id)
