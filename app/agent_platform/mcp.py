"""MCP（Model Context Protocol）客户端与服务器管理。

GitHub / GeoServer / QGIS 的 MCP 工具都通过标准 JSON-RPC 暴露：
    initialize → notifications/initialized → tools/list → tools/call

这里实现三种传输：
  · http  —— POST JSON-RPC（流式 HTTP，可带 mcp-session-id）
  · sse   —— 旧版 HTTP+SSE：先 GET 事件流拿 endpoint，再 POST 消息
  · stdio —— 启动本地命令，按行收发 JSON-RPC

没有引入官方 `mcp` 依赖：桌面端要保持轻量，而且 GeoServer / QGIS 的 MCP
实现大多只用到 tools 子集；自己实现可以让测试注入 FakeTransport，不启动子进程。
"""
from __future__ import annotations

import base64
import json
import os
import queue
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

from .models import MCPServer

PROTOCOL_VERSION = "2024-11-05"

#: MCP 的 HTTP 端点必须同时接受这两类响应（流式 HTTP 可能回 JSON，也可能回事件流）
ACCEPT_MCP = "application/json, text/event-stream"


class MCPError(RuntimeError):
    pass


# ---------------------------------------------------------------- 错误诊断
def _is_html(raw: str, ctype: str = "") -> bool:
    head = (raw or "").lstrip()[:200].lower()
    return ("html" in (ctype or "").lower()
            or head.startswith("<!doctype html") or head.startswith("<html"))


def _html_who(raw: str) -> str:
    """从 HTML 里认出这是谁家的页面，报错时能点名到具体地址。"""
    low = (raw or "").lower()
    if "wicket" in low or "geoserver" in low:
        return "GeoServer 的网页界面"
    if "http status 401" in low:
        return "需要登录的网页"
    if "http status 404" in low:
        return "Tomcat/Jetty 的默认 404 页面"
    if "tomcat" in low:
        return "Tomcat 的默认页面"
    return "一个普通的网页"


def html_endpoint_hint(url: str, raw: str = "", status: int = 0) -> str:
    """「拿回来一个网页」不是网络故障，是地址填错了 —— 直接给能动手改的说法。"""
    who = _html_who(raw) if raw else ""
    extra = f"，看起来是 {who}" if who else ""
    code = f"（HTTP {status}）" if status else ""
    return (
        f"这个地址返回的是网页，不是 MCP 响应{extra}{code}。\n"
        f"地址：{url}\n\n"
        "MCP over HTTP 的地址必须是 MCP 服务自己的 JSON-RPC 端点：\n"
        "· 流式 HTTP：http://<主机>:<端口>/mcp（传输选「HTTP」）\n"
        "· 旧版 SSE：http://<主机>:<端口>/sse（传输选「SSE 事件流」）\n\n"
        "GeoServer 3 自带的 MCP 端点是 http://<主机>:<端口>/geoserver/mcp"
        "（流式 HTTP，要 Basic 凭据）；/geoserver/web 和 /geoserver/rest 是网页和 "
        "REST，填了就会像这样返回网页。\n"
        "只想连 QGIS 的话，用 stdio 传输的 qgis-mcp 最省事。")


def basic_auth_header(username: str, password: str) -> str:
    """造 ``Authorization: Basic …`` 的值（GeoServer 的 MCP 端点要它）。"""
    token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
    return "Basic " + token


def http_error_hint(url: str, code: int, reason: str = "", raw: str = "",
                    ctype: str = "") -> str:
    """把 HTTP 错误码翻译成「下一步该改什么」。"""
    if _is_html(raw, ctype) and code not in (401, 403):
        return html_endpoint_hint(url, raw, code)
    if code in (401, 403):
        return (
            f"服务器要求认证（HTTP {code}）。\n地址：{url}\n\n"
            "在「请求头 JSON」里加上凭据（编辑框里有「Basic 认证…」按钮可以一键填）：\n"
            '  {"Authorization": "Basic ' + "base64(用户名:密码)" + '"}\n'
            "GeoServer 的 MCP 端点（/geoserver/mcp）和 REST 一样受 GeoServer 安全保护，"
            "默认账号 admin / geoserver 对应的就是：\n"
            '  {"Authorization": "Basic YWRtaW46Z2Vvc2VydmVy"}\n'
            "MCP 服务若用 token，则是 \"Authorization\": \"Bearer <token>\"。"
            "已经带凭据还 403，说明账号权限不够（GeoServer 要管理员角色）。")
    detail = _problem_detail(raw, ctype)
    if code == 404:
        base = (f"服务端明确说没有这个端点（HTTP 404）：{detail}\n地址：{url}"
                if detail else
                f"这个路径上没有 MCP 端点（HTTP 404）。\n地址：{url}")
        return base + _no_endpoint_note(detail) + (
            "\n\n确认 MCP 服务已启动，并把路径填对：流式 HTTP 一般是 /mcp，"
            "旧版 SSE 一般是 /sse。如果地址是 GeoServer 的网页或 REST 根地址，"
            "说明还没起 MCP 服务。\n"
            "可以点编辑框里的「自动探测」把常见路径试一遍；MCP 跑在 Docker 里时，"
            "还要确认容器端口已经发布到宿主机（compose 的 ports:），"
            "只在内网可达的话宿主机连不上。")
    if code in (405, 406, 415):
        return (
            f"服务器不接受这次 JSON-RPC 请求（HTTP {code}）。\n地址：{url}\n\n"
            "可能是端点只开了 SSE 事件流（GET），或者是普通 REST 接口。"
            "试试把传输改成「SSE 事件流」，或确认这是 MCP 端点的 URL。")
    return f"HTTP {code}：{(detail or reason or '')[:300]}"


def _problem_detail(raw: str, ctype: str = "") -> str:
    """problem+json（``{"detail": …, "title": …}``）里的原话，别的格式返回空串。"""
    text = (raw or "").strip()
    if not text.startswith("{"):
        return ""
    try:
        payload = json.loads(text)
    except Exception:                           # noqa: BLE001
        return ""
    if not isinstance(payload, dict):
        return ""
    detail = payload.get("detail") or payload.get("title") or payload.get("message")
    return str(detail) if detail else ""


def _no_endpoint_note(detail: str) -> str:
    """Spring 的「No endpoint POST /xxx.」= 服务在跑，但没注册这个端点。"""
    if (detail or "").strip().lower().startswith("no endpoint"):
        return ("\n\n这个地址确实有服务在跑，但没有注册这个 MCP 端点。"
                "GeoServer 3 对未知路径就是这么回的（problem+json），"
                "说明 MCP 扩展/模块没被加载：查容器里有没有 MCP 的 jar、"
                "版本和 GeoServer 是否一致、启动日志里有没有加载失败。"
                "MCP 若是独立容器，确认端口已发布到宿主机。")
    return ""


def _payload_error(payload: dict, url: str, status: int = 0) -> str:
    """problem+json 之类的「服务端说没有这个端点」。"""
    detail = payload.get("detail") or payload.get("title") or payload.get("message")
    return (f"服务端明确说没有这个端点（HTTP {status}）：{detail}\n地址：{url}"
            f"{_no_endpoint_note(str(detail or ''))}\n\n"
            "MCP 端点的路径通常是 /mcp 或 /sse，别填网页/REST 的地址。"
            "可以用「自动探测」按常见路径试一遍；MCP 在 Docker 里时，"
            "确认端口已发布到宿主机。")


# ---------------------------------------------------------------- 端点探测
#: 「自动探测」按顺序试这些路径（相对用户填的地址）
MCP_PROBE_PATHS = ("", "/mcp", "/mcp/", "/sse", "/mcp/sse", "/messages",
                   "/mcp/message", "/message", "/mcp/stream", "/api/mcp")

PROBE_KIND_LABELS = {
    "mcp-json": "MCP 端点（流式 HTTP）",
    "mcp-sse": "MCP 端点（SSE 事件流）",
    "html": "网页（不是 MCP）",
    "auth": "需要认证",
    "not-found": "路径不存在",
    "error": "连不上",
}


def _probe_urls(base_url: str) -> list[str]:
    base = (base_url or "").strip().rstrip("/")
    if not base:
        return []
    if not base.startswith(("http://", "https://")):
        base = "http://" + base
    urls: list[str] = []
    for path in MCP_PROBE_PATHS:
        url = base + path
        if url not in urls:
            urls.append(url)
    # 填的是子路径（如 /geoserver）时，也试试站点根的 /mcp、/sse
    parts = urllib.parse.urlsplit(base)
    if parts.path.strip("/"):
        origin = f"{parts.scheme}://{parts.netloc}"
        for path in ("/mcp", "/sse"):
            url = origin + path
            if url not in urls:
                urls.append(url)
    return urls


def _classify_probe(status: int, ctype: str, body: str) -> tuple[str, str]:
    low = (body or "").lower()
    if status in (401, 403):
        return "auth", f"HTTP {status}"
    if status in (404, 405):
        return "not-found", f"HTTP {status}"
    if _is_html(body, ctype):
        return "html", _html_who(body)
    if "jsonrpc" in low or "protocolversion" in low:
        return "mcp-json", "返回了 JSON-RPC"
    if "event:" in low or "text/event-stream" in (ctype or "").lower():
        return "mcp-sse", "返回了事件流"
    if status == 0:
        return "error", body[:80]
    return "error", f"HTTP {status}"


def probe_mcp_endpoints(base_url: str, timeout: float = 1.5) -> list[dict]:
    """在用户填的地址上试常见 MCP 路径，报告哪种像 MCP 端点。

    用来回答「我 docker 里装了 MCP，地址该怎么填」：把 http://主机:端口 交给它，
    它会依次试 /mcp、/sse、/mcp/message 等，给出每一路的结果。
    """
    body = json.dumps({
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                   "clientInfo": {"name": "gis-agent-probe", "version": "1"}},
    }).encode("utf-8")
    out: list[dict] = []
    for url in _probe_urls(base_url):
        try:
            req = urllib.request.Request(
                url, data=body, method="POST",
                headers={"Content-Type": "application/json", "Accept": ACCEPT_MCP})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = resp.status
                ctype = resp.headers.get("content-type", "") or ""
                text = resp.read(1200).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            status = e.code
            ctype = (e.headers or {}).get("content-type", "") or ""
            try:
                text = e.read(1200).decode("utf-8", "replace")
            except Exception:                   # noqa: BLE001
                text = ""
        except Exception as e:                  # noqa: BLE001
            out.append({"url": url, "kind": "error", "transport": "http",
                        "status": 0, "detail": f"{type(e).__name__}: {e}"[:120]})
            continue
        kind, detail = _classify_probe(status, ctype, text)
        transport = "http"
        if kind in ("not-found", "error"):
            # 也许它是旧版 SSE：POST 不认，GET 事件流才认
            sse_kind, sse_detail = _probe_sse(url, timeout)
            if sse_kind:
                kind, detail, transport = sse_kind, sse_detail, "sse"
        out.append({"url": url, "kind": kind, "transport": transport,
                    "status": status, "detail": detail})
    return out


def _probe_sse(url: str, timeout: float) -> tuple[str, str]:
    try:
        req = urllib.request.Request(url, method="GET",
                                     headers={"Accept": "text/event-stream"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            ctype = resp.headers.get("content-type", "") or ""
            # 事件流不会自己结束，read1 拿到已到达的部分就返回，别等 EOF
            reader = getattr(resp, "read1", None) or resp.read
            head = reader(160).decode("utf-8", "replace")
    except urllib.error.HTTPError:
        return "", ""
    except Exception:                           # noqa: BLE001
        return "", ""
    low = head.lower()
    if "event:" in low or "data:" in low or "text/event-stream" in ctype.lower():
        return "mcp-sse", "GET 返回了事件流"
    return "", ""


class MCPTransport:
    def request(self, method: str, params: dict | None = None,
                timeout: float = 30.0) -> dict:
        raise NotImplementedError

    def notify(self, method: str, params: dict | None = None) -> None:
        return None

    def close(self) -> None:
        return None


class HTTPTransport(MCPTransport):
    def __init__(self, url: str, headers: dict | None = None, timeout: float = 30.0):
        self.url = url
        self.headers = {str(k): str(v) for k, v in (headers or {}).items()}
        self.timeout = timeout
        self.session_id = ""
        self._next_id = 1

    def _post(self, body: dict, timeout: float | None) -> tuple[int, str, str, str]:
        """发一条 JSON-RPC，返回 (status, 正文, content-type, session-id)。"""
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": ACCEPT_MCP}
        headers.update(self.headers)
        if self.session_id:
            headers["mcp-session-id"] = self.session_id
        req = urllib.request.Request(self.url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
                return (resp.status, raw,
                        resp.headers.get("content-type", "") or "",
                        resp.headers.get("mcp-session-id", "") or "")
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", "replace")
            except Exception:                   # noqa: BLE001
                pass
            raise MCPError(http_error_hint(
                self.url, e.code, str(e.reason),
                detail, (e.headers or {}).get("content-type", "") or "")) from e
        except Exception as e:                  # noqa: BLE001
            raise MCPError(f"连不上 MCP 服务（{self.url}）：{e}") from e

    def request(self, method: str, params: dict | None = None,
                timeout: float | None = None) -> dict:
        body: dict = {"jsonrpc": "2.0", "id": self._next_id, "method": method}
        self._next_id += 1
        if params is not None:
            body["params"] = params
        status, raw, ctype, sid = self._post(body, timeout)
        if sid:
            self.session_id = sid
        raw = raw.strip()
        if _is_html(raw, ctype):
            raise MCPError(html_endpoint_hint(self.url, raw, status))
        payloads: list[dict] = []
        if "text/event-stream" in ctype.lower():
            for line in raw.splitlines():
                if line.startswith("data:"):
                    try:
                        payloads.append(json.loads(line[5:].strip()))
                    except Exception:           # noqa: BLE001
                        continue
        elif not raw:
            raise MCPError(
                f"端点没有返回内容（HTTP {status}）。\n地址：{self.url}\n\n"
                "MCP 端点应该回 JSON-RPC 结果；空响应通常说明这个地址不是 MCP 端点。")
        else:
            try:
                parsed = json.loads(raw)
            except Exception:                   # noqa: BLE001
                raise MCPError(
                    f"返回内容不是 JSON（HTTP {status}，Content-Type: "
                    f"{ctype or '未知'}）：{raw[:200]}\n地址：{self.url}\n\n"
                    "MCP 端点必须回 JSON-RPC（或 text/event-stream）。") from None
            payloads = parsed if isinstance(parsed, list) else [parsed]
        for payload in payloads:
            if not isinstance(payload, dict):
                continue
            if payload.get("jsonrpc") is None and (
                    payload.get("detail") or payload.get("title")):
                raise MCPError(_payload_error(payload, self.url, status))
            if str(payload.get("id")) != str(body["id"]):
                continue
            if payload.get("error"):
                err = payload["error"]
                raise MCPError(str(err.get("message") if isinstance(err, dict) else err))
            return payload.get("result") or {}
        raise MCPError(
            f"没有收到匹配的 JSON-RPC 响应（HTTP {status}）。\n地址：{self.url}\n\n"
            "响应里没有这条请求的 id，通常说明这个地址不是 MCP 端点。")

    def notify(self, method: str, params: dict | None = None) -> None:
        """通知没有 id、也没有响应，但流式 HTTP 服务端要求真的发出来。"""
        body: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = params
        self._post(body, self.timeout)


class SSETransport(MCPTransport):
    """旧版 MCP HTTP+SSE 传输（协议 2024-11-05）。

    GET 事件流 → 服务端用 ``event: endpoint`` 给出「发消息的地址」→
    客户端 POST JSON-RPC 到那个地址 → 响应从同一条事件流的
    ``event: message`` 回来。FastMCP / 老版 MCP SDK 的 ``/sse`` 就是这套。
    """

    def __init__(self, url: str, headers: dict | None = None, timeout: float = 30.0):
        self.url = url
        self.headers = {str(k): str(v) for k, v in (headers or {}).items()}
        self.timeout = timeout
        self.session_id = ""
        self._next_id = 1
        self._queue: queue.Queue[dict] = queue.Queue()
        self._ready = threading.Event()
        self._post_url = ""
        self._error = ""
        self._stream = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------ 事件流
    def _ensure(self) -> None:
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._read_stream, daemon=True)
                self._thread.start()
        if not self._ready.wait(self.timeout):
            raise MCPError(
                f"SSE 连接超时：{self.timeout:.0f}s 内没有收到 endpoint 事件。\n"
                f"地址：{self.url}\n\n"
                "确认这是 MCP 的 SSE 端点（一般是 /sse），且服务已经启动；"
                "如果服务走的是流式 HTTP，请把传输改回「HTTP」并填 /mcp。")
        if self._error:
            raise MCPError(self._error)

    def _read_stream(self) -> None:
        headers = {"Accept": "text/event-stream", "Cache-Control": "no-cache"}
        headers.update(self.headers)
        req = urllib.request.Request(self.url, headers=headers, method="GET")
        try:
            resp = urllib.request.urlopen(req, timeout=max(self.timeout, 60))
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", "replace")
            except Exception:                   # noqa: BLE001
                pass
            self._error = http_error_hint(self.url, e.code, str(e.reason), detail,
                                          (e.headers or {}).get("content-type", "") or "")
            self._ready.set()
            return
        except Exception as e:                  # noqa: BLE001
            self._error = f"连不上 MCP 服务（{self.url}）：{e}"
            self._ready.set()
            return
        self._stream = resp
        ctype = resp.headers.get("content-type", "") or ""
        if "text/event-stream" not in ctype.lower():
            try:
                raw = resp.read(2000).decode("utf-8", "replace")
            except Exception:                   # noqa: BLE001
                raw = ""
            if _is_html(raw, ctype):
                self._error = html_endpoint_hint(self.url, raw, resp.status)
            else:
                self._error = (
                    f"这个地址没有返回 SSE 事件流（Content-Type: {ctype or '未知'}）。\n"
                    f"地址：{self.url}\n\n"
                    "SSE 端点的响应头必须是 text/event-stream（一般是 /sse）。")
            self._ready.set()
            return
        try:
            self._consume(resp)
        except Exception as e:                  # noqa: BLE001
            self._error = self._error or f"SSE 事件流中断：{e}"
        finally:
            self._ready.set()

    def _consume(self, resp) -> None:
        event = ""
        data: list[str] = []
        while True:
            raw_line = resp.readline()
            if not raw_line:
                break
            line = raw_line.decode("utf-8", "replace").rstrip("\r\n")
            if not line:
                if data:
                    self._dispatch(event, "\n".join(data))
                event, data = "", []
                continue
            if line.startswith(":"):            # 注释/心跳
                continue
            field, _, value = line.partition(":")
            if value.startswith(" "):
                value = value[1:]
            if field == "event":
                event = value.strip()
            elif field == "data":
                data.append(value)
        if data:
            self._dispatch(event, "\n".join(data))

    def _dispatch(self, event: str, data: str) -> None:
        text = (data or "").strip()
        low = text.lower()
        if (event == "endpoint"
                or (not event and (low.startswith("/") or low.startswith("http")))):
            self._post_url = urllib.parse.urljoin(self.url, text)
            self._ready.set()
            return
        if event in ("message", "") and text.startswith("{"):
            try:
                payload = json.loads(text)
            except Exception:                   # noqa: BLE001
                return
            if isinstance(payload, dict):
                if payload.get("error") and payload.get("id") is None:
                    # 服务端推送的错误（没有 id）也留下来，等请求超时时一起报
                    self._error = str((payload.get("error") or {}).get("message")
                                      or payload.get("error"))
                self._queue.put(payload)

    # ------------------------------------------------------------ 请求
    def request(self, method: str, params: dict | None = None,
                timeout: float | None = None) -> dict:
        self._ensure()
        limit = timeout or self.timeout
        body: dict = {"jsonrpc": "2.0", "id": self._next_id, "method": method}
        self._next_id += 1
        if params is not None:
            body["params"] = params
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": ACCEPT_MCP}
        headers.update(self.headers)
        if self.session_id:
            headers["mcp-session-id"] = self.session_id
        if not self._post_url:
            raise MCPError(f"SSE 端点没有给出消息地址。\n地址：{self.url}")
        req = urllib.request.Request(self._post_url, data=data, headers=headers,
                                     method="POST")
        try:
            with urllib.request.urlopen(req, timeout=limit) as resp:
                sid = resp.headers.get("mcp-session-id")
                if sid:
                    self.session_id = sid
                raw = resp.read().decode("utf-8", "replace").strip()
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", "replace")
            except Exception:                   # noqa: BLE001
                pass
            raise MCPError(http_error_hint(self._post_url, e.code, str(e.reason),
                                           detail)) from e
        except Exception as e:                  # noqa: BLE001
            raise MCPError(f"发消息失败（{self._post_url}）：{e}") from e
        if raw.startswith("{"):                 # 有的服务端直接在 POST 里回结果
            try:
                direct = json.loads(raw)
            except Exception:                   # noqa: BLE001
                direct = None
            if isinstance(direct, dict) and str(direct.get("id")) == str(body["id"]):
                if direct.get("error"):
                    err = direct["error"]
                    raise MCPError(str(err.get("message")
                                       if isinstance(err, dict) else err))
                return direct.get("result") or {}
        deadline = time.time() + limit
        while time.time() < deadline:
            remain = max(0.05, deadline - time.time())
            try:
                payload = self._queue.get(timeout=remain)
            except queue.Empty:
                break
            if str(payload.get("id")) != str(body["id"]):
                continue
            if payload.get("error"):
                err = payload["error"]
                raise MCPError(str(err.get("message") if isinstance(err, dict) else err))
            return payload.get("result") or {}
        raise MCPError(
            f"等待 SSE 响应超时（{limit:.0f}s）。\n地址：{self.url}"
            + (f"\n服务端提示：{self._error}" if self._error else ""))

    def notify(self, method: str, params: dict | None = None) -> None:
        self._ensure()
        if not self._post_url:
            return
        body: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = params
        req = urllib.request.Request(
            self._post_url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", **self.headers}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                resp.read()
        except Exception:                       # noqa: BLE001 - 通知失败不该挡住初始化
            pass

    def close(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.close()
            except Exception:                   # noqa: BLE001
                pass


class StdioTransport(MCPTransport):
    def __init__(self, command: str, args: list[str] | None = None,
                 env: dict | None = None, cwd: str | None = None,
                 timeout: float = 30.0):
        self.command = command
        self.args = list(args or [])
        self.env = {**os.environ, **{str(k): str(v) for k, v in (env or {}).items()}}
        self.cwd = cwd
        self.timeout = timeout
        self._proc: subprocess.Popen | None = None
        self._queue: queue.Queue[dict] = queue.Queue()
        self._reader: threading.Thread | None = None
        self._stderr: threading.Thread | None = None
        self._next_id = 1
        self._lock = threading.Lock()
        self.stderr_tail = ""

    def _ensure(self) -> None:
        if self._proc is not None:
            return
        if not self.command:
            raise MCPError("stdio MCP 没有配置启动命令")
        try:
            self._proc = subprocess.Popen(
                [self.command, *self.args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                bufsize=1, env=self.env, cwd=self.cwd)
        except FileNotFoundError as e:
            raise MCPError(
                f"找不到命令「{self.command}」：它不在 PATH 里，或者没安装。\n"
                "把「启动命令」改成可执行文件的完整路径，或先安装它"
                "（例如 pip install qgis-mcp）。") from e
        except Exception as e:                  # noqa: BLE001
            raise MCPError(f"无法启动 MCP 命令「{self.command}」：{e}") from e
        self._reader = threading.Thread(target=self._read_stdout, daemon=True)
        self._stderr = threading.Thread(target=self._read_stderr, daemon=True)
        self._reader.start()
        self._stderr.start()

    def _read_stdout(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except Exception:                   # noqa: BLE001
                continue
            if isinstance(payload, dict):
                self._queue.put(payload)

    def _read_stderr(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        for line in proc.stderr:
            self.stderr_tail = (self.stderr_tail + line)[-2000:]

    def request(self, method: str, params: dict | None = None,
                timeout: float | None = None) -> dict:
        self._ensure()
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise MCPError("MCP 进程没有 stdin")
        with self._lock:
            req_id = self._next_id
            self._next_id += 1
            body: dict = {"jsonrpc": "2.0", "id": req_id, "method": method}
            if params is not None:
                body["params"] = params
            try:
                proc.stdin.write(json.dumps(body, ensure_ascii=False) + "\n")
                proc.stdin.flush()
            except Exception as e:              # noqa: BLE001
                raise MCPError(f"写入 MCP 失败：{e}") from e
            deadline = time.time() + (timeout or self.timeout)
            while time.time() < deadline:
                remain = max(0.05, deadline - time.time())
                try:
                    payload = self._queue.get(timeout=remain)
                except queue.Empty:
                    break
                if payload.get("id") != req_id:
                    continue
                if payload.get("error"):
                    err = payload["error"]
                    raise MCPError(str(err.get("message") if isinstance(err, dict)
                                       else err))
                return payload.get("result") or {}
        detail = self.stderr_tail.strip().splitlines()[-1:] or []
        raise MCPError("等待 MCP 响应超时" + (f"（{detail[0][:160]}）" if detail else ""))

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except Exception:                       # noqa: BLE001
            pass
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except Exception:                       # noqa: BLE001
            try:
                proc.kill()
            except Exception:                   # noqa: BLE001
                pass


class MCPClient:
    def __init__(self, transport: MCPTransport):
        self.transport = transport
        self._initialized = False
        self.tools: list[dict] = []

    def initialize(self) -> dict:
        result = self.transport.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "gis-agent", "version": "1.0"},
        })
        try:
            self.transport.notify("notifications/initialized", {})
        except Exception:                       # noqa: BLE001
            pass
        self._initialized = True
        return result

    def list_tools(self) -> list[dict]:
        if not self._initialized:
            self.initialize()
        result = self.transport.request("tools/list", {})
        tools = result.get("tools") if isinstance(result, dict) else []
        self.tools = [dict(t) for t in (tools or []) if isinstance(t, dict)]
        return self.tools

    def call_tool(self, name: str, args: dict | None = None) -> dict:
        if not self._initialized:
            self.initialize()
        result = self.transport.request("tools/call", {
            "name": name, "arguments": dict(args or {}),
        })
        return result if isinstance(result, dict) else {"content": result}

    def close(self) -> None:
        self.transport.close()


def tool_text(result: dict) -> str:
    parts: list[str] = []
    for item in (result or {}).get("content") or []:
        if isinstance(item, dict):
            if item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
            elif item.get("type") == "resource":
                parts.append(str(item.get("resource") or ""))
        elif isinstance(item, str):
            parts.append(item)
    if not parts and result:
        parts.append(json.dumps(result, ensure_ascii=False)[:3000])
    return "\n".join(p for p in parts if p).strip()


@dataclass
class MCPToolInfo:
    server_id: str
    name: str
    title: str
    description: str
    schema: dict

    def to_dict(self) -> dict:
        return {"server_id": self.server_id, "name": self.name, "title": self.title,
                "description": self.description, "schema": self.schema}


class MCPManager:
    def __init__(self, servers: list[MCPServer] | None = None,
                 transport_factory: Callable[[MCPServer], MCPTransport] | None = None):
        self.servers = servers or []
        self._factory = transport_factory or self._default_transport
        self._clients: dict[str, MCPClient] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _default_transport(server: MCPServer) -> MCPTransport:
        if server.transport == "stdio":
            return StdioTransport(server.command, server.args, server.env)
        if not server.url:
            raise MCPError(f"{server.name or 'MCP'} 是 HTTP 传输，但没有填 url")
        if server.transport == "sse":
            return SSETransport(server.url, server.headers)
        return HTTPTransport(server.url, server.headers)

    def replace(self, servers: list[MCPServer]) -> None:
        self.close()
        self.servers = servers

    def close(self) -> None:
        for client in self._clients.values():
            try:
                client.close()
            except Exception:                   # noqa: BLE001
                pass
        self._clients.clear()

    def _client(self, server: MCPServer) -> MCPClient:
        with self._lock:
            client = self._clients.get(server.id)
            if client is None:
                client = MCPClient(self._factory(server))
                self._clients[server.id] = client
            return client

    def refresh(self, server: MCPServer) -> list[dict]:
        try:
            client = self._client(server)
            tools = client.list_tools()
            server.tools = tools
            server.last_error = ""
            server.last_seen = time.time()
            return tools
        except Exception as e:                  # noqa: BLE001
            server.last_error = str(e)[:500]
            server.last_seen = time.time()
            raise

    def list_tools(self, server: MCPServer) -> list[MCPToolInfo]:
        if not server.tools:
            self.refresh(server)
        out: list[MCPToolInfo] = []
        for tool in server.tools:
            name = str(tool.get("name") or "")
            if not name:
                continue
            schema = tool.get("inputSchema") or tool.get("schema") or {"type": "object"}
            out.append(MCPToolInfo(server.id, name,
                                   str(tool.get("title") or name),
                                   str(tool.get("description") or ""),
                                   schema if isinstance(schema, dict) else {}))
        return out

    def call(self, server: MCPServer, name: str, args: dict | None = None) -> dict:
        client = self._client(server)
        return client.call_tool(name, args)
