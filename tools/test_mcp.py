"""MCP 客户端回归：三种传输 + 「返回网页而不是 JSON」的诊断。

用一个本地假 MCP 服务（http.server）复现真实环境：
  · POST /mcp            —— 流式 HTTP，回 JSON-RPC（同时校验 Accept 头）
  · POST /mcp-sse        —— 流式 HTTP，回 text/event-stream 正文
  · GET  /geoserver/     —— GeoServer 网页（用户报错的那一页）
  · POST /geoserver/mcp  —— problem+json 404（"No endpoint POST …"）
  · POST /auth           —— 401
  · POST /empty          —— 202 空响应
  · GET  /sse + /messages —— 旧版 HTTP+SSE 传输

用法：.venv\\Scripts\\python.exe tools\\test_mcp.py
"""
from __future__ import annotations

import json
import queue
import shutil
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.agent_platform import Platform  # noqa: E402
from app.agent_platform.mcp import (  # noqa: E402
    HTTPTransport, MCPClient, MCPError, MCPManager, SSETransport,
    StdioTransport, basic_auth_header, html_endpoint_hint, probe_mcp_endpoints)
from app.agent_platform.models import MCPServer  # noqa: E402

TMP = ROOT / ".mcp_test"
checks: list[tuple[str, bool, object, object]] = []


def check(label: str, got, want) -> None:
    ok = got == want
    checks.append((label, ok, got, want))
    print(f"  {'OK' if ok else '!!'}  {label}: {got!r}")


def has(label: str, text: str, needle: str) -> None:
    ok = needle in (text or "")
    checks.append((label, ok, (text or "")[:160], needle))
    print(f"  {'OK' if ok else '!!'}  {label}: {'命中' if ok else '缺失'} {needle!r}")


WICKET_HTML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
    '<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Strict//EN" '
    '"http://www.w3.org/TR/xhtml1/DTD/xhtml1-strict.dtd">\n'
    '<html xmlns="http://www.w3.org/1999/xhtml" '
    'xmlns:wicket="http://wicket.apache.org" lang="en"><head>'
    "<title>GeoServer: Welcome</title></head><body>GeoServer</body></html>")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:       # 测试里不要刷屏
        pass

    # ------------------------------------------------------------ 工具
    def _send(self, code: int, body: bytes = b"", ctype: str = "application/json",
              extra: dict | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _jsonrpc(self, body: dict) -> dict:
        method = body.get("method")
        if method == "initialize":
            return {"jsonrpc": "2.0", "id": body.get("id"), "result": {
                "protocolVersion": "2024-11-05", "capabilities": {},
                "serverInfo": {"name": "fake-mcp", "version": "1"}}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": body.get("id"), "result": {"tools": [
                {"name": "list_layers", "title": "列图层",
                 "description": "列出 GeoServer 图层",
                 "inputSchema": {"type": "object", "properties": {}}}]}}
        if method == "tools/call":
            return {"jsonrpc": "2.0", "id": body.get("id"), "result": {
                "content": [{"type": "text", "text": "ok"}]}}
        return {"jsonrpc": "2.0", "id": body.get("id"), "result": {}}

    # ------------------------------------------------------------ GET
    def do_GET(self) -> None:                   # noqa: N802
        path = urllib.parse.urlparse(self.path).path
        self.server.seen.append(("GET", path, dict(self.headers), None))
        if path in ("/geoserver", "/geoserver/", "/geoserver/web/"):
            self._send(200, WICKET_HTML.encode(), "text/html;charset=UTF-8")
            return
        if path == "/sse":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(b"event: endpoint\ndata: /messages?session_id=abc\n\n")
            self.wfile.flush()
            while True:
                try:
                    payload = self.server.sse_queue.get(timeout=15)
                except queue.Empty:
                    break
                line = f"event: message\ndata: {json.dumps(payload)}\n\n"
                try:
                    self.wfile.write(line.encode())
                    self.wfile.flush()
                except Exception:               # noqa: BLE001
                    break
            return
        self._send(404, json.dumps(
            {"detail": f"No endpoint GET {path}.", "instance": path,
             "status": 404, "title": "Not Found"}).encode(),
            "application/problem+json")

    # ------------------------------------------------------------ POST
    def do_POST(self) -> None:                  # noqa: N802
        path = urllib.parse.urlparse(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8", "replace") if length else ""
        try:
            body = json.loads(raw) if raw else {}
        except Exception:                       # noqa: BLE001
            body = {}
        self.server.seen.append(("POST", path, dict(self.headers), body))
        accept = str(self.headers.get("Accept") or "")
        if path in ("/geoserver", "/geoserver/"):
            # 真实情况：GeoServer 前面的网关对任何方法都回同一个网页
            self._send(200, WICKET_HTML.encode(), "text/html;charset=UTF-8")
            return
        if path == "/geoserver/mcp":
            self._send(404, json.dumps(
                {"detail": "No endpoint POST /geoserver/mcp.",
                 "instance": "/geoserver/mcp", "status": 404,
                 "title": "Not Found"}).encode(), "application/problem+json")
            return
        if path == "/auth":
            self._send(401, b"<html><body>HTTP Status 401 - Unauthorized</body></html>",
                       "text/html;charset=utf-8")
            return
        if path == "/secure/mcp":
            # GeoServer 3 的 MCP 端点：无凭据 403，带 Basic 才给 JSON-RPC
            if not str(self.headers.get("Authorization") or "").startswith("Basic "):
                self._send(403, b"<html><body>HTTP Status 403 - Forbidden</body></html>",
                           "text/html;charset=utf-8")
                return
            if "text/event-stream" not in accept:
                self._send(406, b'{"detail":"Accept must include text/event-stream"}',
                           "application/json")
                return
            self._send(200, json.dumps(self._jsonrpc(body)).encode(),
                       "application/json;charset=UTF-8")
            return
        if path == "/empty":
            self._send(202, b"")
            return
        if path == "/messages":
            if body.get("id") is not None:
                self.server.sse_queue.put(self._jsonrpc(body))
            self._send(202, b"")
            return
        if path in ("/mcp", "/mcp-sse"):
            if "text/event-stream" not in accept:
                # 真实的流式 HTTP 服务端会这样拒绝（406），旧客户端就卡在这
                self._send(406, b'{"detail":"Accept must include text/event-stream"}',
                           "application/json")
                return
            payload = self._jsonrpc(body)
            if path == "/mcp-sse":
                text = f"event: message\ndata: {json.dumps(payload)}\n\n"
                self._send(200, text.encode(), "text/event-stream")
            else:
                self._send(200, json.dumps(payload).encode(), "application/json",
                           {"mcp-session-id": "sess-42"} if body.get("id") == 1 else None)
            return
        self._send(404, json.dumps(
            {"detail": f"No endpoint POST {path}.", "instance": path,
             "status": 404, "title": "Not Found"}).encode(),
            "application/problem+json")


def serve() -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    server.seen = []
    server.sse_queue = queue.Queue()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main() -> int:
    if TMP.exists():
        shutil.rmtree(TMP, ignore_errors=True)
    TMP.mkdir(parents=True, exist_ok=True)
    server = serve()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    print("[1] 流式 HTTP：Accept 头 + session id + JSON / 事件流两种响应")
    t = HTTPTransport(base + "/mcp", timeout=10)
    result = MCPClient(t).list_tools()
    check("拿到工具", [x["name"] for x in result], ["list_layers"])
    check("记下 mcp-session-id", t.session_id, "sess-42")
    accepts = [h.get("Accept", "") for m, p, h, b in server.seen
               if m == "POST" and p == "/mcp"]
    check("Accept 同时要 json 和事件流",
          all("text/event-stream" in a and "application/json" in a for a in accepts),
          True)
    sse_body = MCPClient(HTTPTransport(base + "/mcp-sse", timeout=10)).list_tools()
    check("事件流格式的正文也能解出工具", [x["name"] for x in sse_body], ["list_layers"])

    print("[2] 返回网页（用户这次的情况）：给出能照做的地址说明")
    try:
        HTTPTransport(base + "/geoserver/", timeout=10).request("initialize", {})
        msg = ""
    except MCPError as e:
        msg = str(e)
    has("认出这是 GeoServer 网页", msg, "GeoServer 的网页界面")
    has("说明是网页不是 MCP", msg, "返回的是网页")
    has("给出 /mcp 正确写法", msg, "/mcp")
    has("给出 /sse 正确写法", msg, "/sse")
    has("带上用户填的地址", msg, base + "/geoserver/")

    print("[3] problem+json / 401 / 空响应 各有各的说法")
    try:
        HTTPTransport(base + "/geoserver/mcp", timeout=10).request("tools/list", {})
        m1 = ""
    except MCPError as e:
        m1 = str(e)
    has("problem+json 说没有端点", m1, "没有这个端点")
    has("problem+json 带上服务端原话", m1, "No endpoint POST /geoserver/mcp")
    try:
        HTTPTransport(base + "/auth", timeout=10).request("initialize", {})
        m2 = ""
    except MCPError as e:
        m2 = str(e)
    has("401 提示认证", m2, "要求认证")
    has("401 提示怎么配请求头", m2, "Authorization")
    try:
        HTTPTransport(base + "/empty", timeout=10).request("initialize", {})
        m3 = ""
    except MCPError as e:
        m3 = str(e)
    has("空响应说可能不是 MCP 端点", m3, "不是 MCP 端点")

    print("[4] SSE 传输：端点握手 + 发消息 + 事件流取响应")
    sse = SSETransport(base + "/sse", timeout=15)
    client = MCPClient(sse)
    tools = client.list_tools()
    check("SSE 也能列工具", [x["name"] for x in tools], ["list_layers"])
    called = client.call_tool("list_layers", {"workspace": "demo"})
    check("SSE 能调工具", called.get("content", [{}])[0].get("text"), "ok")
    posts = [p for m, p, h, b in server.seen if m == "POST" and p == "/messages"]
    check("消息发到 endpoint 给的地址", posts[:1], ["/messages"])
    sse.close()

    print("[5] 传输选择与错误文案入口")
    check("http → HTTPTransport",
          type(MCPManager._default_transport(
              MCPServer(transport="http", url=base + "/mcp"))).__name__,
          "HTTPTransport")
    check("sse → SSETransport",
          type(MCPManager._default_transport(
              MCPServer(transport="sse", url=base + "/sse"))).__name__,
          "SSETransport")
    check("stdio → StdioTransport",
          type(MCPManager._default_transport(
              MCPServer(transport="stdio", command="qgis-mcp"))).__name__,
          "StdioTransport")
    check("sse 能存进配置", MCPServer.from_dict({"transport": "sse"}).transport, "sse")
    try:
        MCPManager._default_transport(MCPServer(transport="http", url="", name="GeoServer MCP"))
        no_url = ""
    except MCPError as e:
        no_url = str(e)
    has("没填 url 说清楚是哪个服务", no_url, "GeoServer MCP")
    has("提示直接给结论", html_endpoint_hint(base + "/x", WICKET_HTML), "GeoServer")

    print("[6] 平台：测试连接失败的原因会写回列表状态")
    platform = Platform(root=TMP)
    platform.store.upsert("mcp_servers", {
        "name": "测试用网页地址", "transport": "http",
        "url": base + "/geoserver/", "enabled": True})
    broken = [s for s in platform.store.mcp_servers() if s.name == "测试用网页地址"][0]
    try:
        platform.refresh_mcp(broken.id)
        err = ""
    except MCPError as e:
        err = str(e)
    has("测试连接报网页错误", err, "返回的是网页")
    saved = [s for s in platform.store.mcp_servers() if s.id == broken.id][0]
    has("状态列留下失败原因", saved.last_error, "返回的是网页")
    check("失败时工具数为 0", len(saved.tools), 0)
    platform.close()

    print("[7] 自动探测：把常见 MCP 路径试一遍，找到就报出来")
    hits = probe_mcp_endpoints(base, timeout=5)
    json_hits = [h for h in hits if h["kind"] == "mcp-json"]
    check("探测到 /mcp 是 MCP 端点",
          [h["url"] for h in json_hits], [base + "/mcp"])
    check("探测结果带传输类型", json_hits[0]["transport"] if json_hits else "", "http")
    check("没填协议也能探测",
          [h["url"] for h in probe_mcp_endpoints(
              base.replace("http://", ""), timeout=5) if h["kind"] == "mcp-json"],
          [base + "/mcp"])
    sse_hits = [h for h in probe_mcp_endpoints(base + "/sse", timeout=5)
                if h["kind"] == "mcp-sse"]
    check("探测到 SSE 端点", bool(sse_hits), True)
    check("SSE 端点传输是 sse", sse_hits[0]["transport"] if sse_hits else "", "sse")
    geo_hits = probe_mcp_endpoints(base + "/geoserver", timeout=5)
    check("填子路径时也会试站点根 /mcp",
          [h["url"] for h in geo_hits if h["kind"] == "mcp-json"], [base + "/mcp"])
    check("网页地址本身被标成网页",
          [h["kind"] for h in geo_hits if h["url"] == base + "/geoserver"], ["html"])
    dead = probe_mcp_endpoints("http://127.0.0.1:1/geoserver", timeout=2)
    check("连不上时探测不到 MCP 端点",
          [h for h in dead if h["kind"].startswith("mcp-")], [])
    check("连不上时逐条报 error", [h["kind"] for h in dead][:2], ["error", "error"])

    print("[8] 认证：GeoServer 的 /geoserver/mcp 要 Basic 凭据（用户这次的 403）")
    try:
        HTTPTransport(base + "/secure/mcp", timeout=10).request("initialize", {})
        m4 = ""
    except MCPError as e:
        m4 = str(e)
    has("403 说要认证", m4, "要求认证")
    has("提示去填「请求头 JSON」", m4, "请求头 JSON")
    has("给出 GeoServer 默认凭据", m4, "YWRtaW46Z2Vvc2VydmVy")
    check("basic_auth_header 编码正确",
          basic_auth_header("admin", "geoserver"), "Basic YWRtaW46Z2Vvc2VydmVy")
    secured = MCPClient(HTTPTransport(
        base + "/secure/mcp", timeout=10,
        headers={"Authorization": basic_auth_header("admin", "geoserver")}))
    check("带凭据后能列出工具", [t["name"] for t in secured.list_tools()],
          ["list_layers"])
    secured.close()
    try:
        StdioTransport("definitely-not-a-command-xyz", timeout=5).request("initialize", {})
        m5 = ""
    except MCPError as e:
        m5 = str(e)
    has("命令不存在时给出下一步", m5, "不在 PATH 里")

    server.shutdown()
    shutil.rmtree(TMP, ignore_errors=True)

    bad = [c for c in checks if not c[1]]
    print()
    if bad:
        print(f"结论: FAIL（{len(bad)} 项）")
        for label, _, got, want in bad:
            print(f"  - {label}: got={got!r} want={want!r}")
        return 1
    print(f"结论: PASS（{len(checks)} 项）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
