"""远控通道：把运行事件推到外部系统。

只做**出站**：平台不会因为配了通道就变成可被远程调用的服务器。当前实现
webhook 推送；websocket / 远程 MCP 先保留配置位，避免在没有明确协议时
假装已经打通。

推送走后台队列，不阻塞 Agent 线程；失败只记录在通道的 last_error，
不会影响本轮分析结果。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import queue
import threading
import time
import urllib.request
from typing import Callable

from .models import RemoteChannel


class RemoteError(RuntimeError):
    pass


class RemoteBridge:
    def __init__(self, channels: list[RemoteChannel] | None = None,
                 post: Callable | None = None):
        self.channels: list[RemoteChannel] = list(channels or [])
        self._post = post or self._http_post
        self._queue: queue.Queue = queue.Queue(maxsize=80)
        self._worker: threading.Thread | None = None
        self._lock = threading.Lock()
        self._closed = False
        self.errors: dict[str, str] = {}

    def replace(self, channels: list[RemoteChannel]) -> None:
        self.channels = list(channels or [])

    # ------------------------------------------------------------ 投递
    def send(self, event: str, payload: dict) -> int:
        """把事件放进队列，返回匹配到的通道数。绝不抛出网络错误。"""
        if self._closed:
            return 0
        matched = [ch for ch in self.channels
                   if ch.enabled and ch.kind == "webhook" and ch.endpoint
                   and (not ch.events or event in ch.events or "*" in ch.events)]
        if not matched:
            return 0
        self._ensure_worker()
        for ch in matched:
            try:
                self._queue.put_nowait((ch, event, dict(payload or {})))
            except queue.Full:
                self.errors[ch.id] = "事件队列已满，丢弃最新事件"
        return len(matched)

    def deliver(self, channel: RemoteChannel, event: str, payload: dict,
                timeout: float = 4.0) -> None:
        """同步投递一次（测试 / 手动发送用）。"""
        if channel.kind != "webhook":
            raise RemoteError(f"暂不支持 {channel.kind} 通道的主动投递")
        if not channel.endpoint.startswith(("http://", "https://")):
            raise RemoteError("端点必须是 http(s)://")
        body = json.dumps({
            "event": event,
            "sent_at": time.time(),
            "data": payload,
        }, ensure_ascii=False, default=str).encode("utf-8")
        headers = {"Content-Type": "application/json",
                   "User-Agent": "gis-agent-platform/1.0",
                   "X-GIS-Agent-Event": event}
        if channel.token:
            digest = hmac.new(channel.token.encode("utf-8"), body,
                              hashlib.sha256).hexdigest()
            headers["X-GIS-Agent-Signature"] = f"sha256={digest}"
        self._post(channel.endpoint, body, headers, timeout)
        self.errors.pop(channel.id, None)

    def drain(self, timeout: float = 2.0) -> None:
        """等队列清空（测试用）。"""
        deadline = time.time() + timeout
        while time.time() < deadline and not self._queue.empty():
            time.sleep(0.01)
        time.sleep(0.02)

    # ------------------------------------------------------------ 后台
    def _ensure_worker(self) -> None:
        with self._lock:
            if self._worker is not None and self._worker.is_alive():
                return
            self._worker = threading.Thread(target=self._loop, name="remote-bridge",
                                            daemon=True)
            self._worker.start()

    def _loop(self) -> None:
        while not self._closed:
            try:
                item = self._queue.get(timeout=0.3)
            except queue.Empty:
                continue
            if item is None:
                return
            channel, event, payload = item
            try:
                self.deliver(channel, event, payload)
            except Exception as e:              # noqa: BLE001
                self.errors[channel.id] = str(e)[:300]
            finally:
                try:
                    self._queue.task_done()
                except Exception:               # noqa: BLE001
                    pass

    def close(self) -> None:
        self._closed = True
        try:
            self._queue.put_nowait(None)
        except Exception:                       # noqa: BLE001
            pass
        worker = self._worker
        if worker is not None and worker.is_alive():
            worker.join(timeout=0.8)

    @staticmethod
    def _http_post(url: str, body: bytes, headers: dict, timeout: float) -> None:
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                code = int(getattr(resp, "status", 200) or 200)
                if code >= 300:
                    raise RemoteError(f"远端返回 HTTP {code}")
        except RemoteError:
            raise
        except Exception as e:                  # noqa: BLE001
            raise RemoteError(f"推送失败：{e}") from e
