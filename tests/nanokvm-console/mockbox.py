"""A local stand-in for a NanoKVM's MCP endpoint, for the nanokvm-console tests. No real box is
contacted: everything listens on 127.0.0.1.

By default it answers the way a NanoKVM-Go box does, as read from NanoKVM-Go's source and checked
against the MCP SDK release that source pins (modelcontextprotocol/go-sdk v1.6.1):

- TLS with a self-signed key pair made by the device's own command, CN=localhost
  (debhelper/packages/nanokvm-go/rootfs/kvmapp/scripts/nanokvm.sh);
- a Bearer API key; a missing or wrong key gets 401 {"error":"invalid MCP API key"}, a disabled
  MCP service 403 (server/service/ai/auth.go);
- a POST must be application/json and accept both JSON and SSE (415, 400); an unknown
  Mcp-Session-Id gets 404 "session not found"; DELETE ends a session with 204; a notification
  gets 202; on a new session, anything but initialize gets a JSON-RPC error (go-sdk
  mcp/streamable.go and mcp/server.go);
- responses are text/event-stream, because NanoKVM-Go passes the SDK no handler options
  (server/service/ai/mcp.go NewMCPHandler); json_responses=True switches to application/json;
- sessions never expire on their own; restart() drops them all, as a reboot does.

device-tools.json is the tools/list the SDK produces from NanoKVM-Go's tool parameter types
(tests/nanokvm-console/test_go_sdk_conformance.py regenerates and compares it).

Every keyword argument beyond those is a fault a test injects on purpose.
"""

import itertools
import json
import os
import socket
import ssl
import subprocess
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "device-tools.json")) as fh:
    DEVICE_TOOLS = json.load(fh)

# The pipeline the plugin's README gives for turning the box's certificate into its pin.
PIN_PIPELINE = ("openssl x509 -pubkey -noout | openssl pkey -pubin -outform der"
                " | openssl dgst -sha256 -binary | openssl enc -base64 -A")

REASONS = {200: "OK", 202: "Accepted", 204: "No Content", 302: "Found", 400: "Bad Request",
           401: "Unauthorized", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed",
           415: "Unsupported Media Type", 500: "Internal Server Error"}

IMAGE = {"type": "image", "data": "/9j/2Q==", "mimeType": "image/jpeg"}


def make_cert(directory, name):
    """A key pair made as the device makes its own, and its pin from PIN_PIPELINE."""
    crt, key = os.path.join(directory, name + ".crt"), os.path.join(directory, name + ".key")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-keyout", key, "-out", crt,
                    "-days", "3650", "-nodes", "-subj", "/CN=localhost"], check=True, capture_output=True)
    with open(crt, "rb") as fh:
        pin = subprocess.run(["sh", "-c", PIN_PIPELINE], input=fh.read(), check=True,
                             capture_output=True).stdout.decode().strip()
    return crt, key, pin


class Request:
    def __init__(self, method, path, headers, body):
        self.method, self.path, self.headers, self.body = method, path, headers, body
        self.message = json.loads(body) if body else None

    @property
    def rpc(self):
        return (self.message or {}).get("method")

    @property
    def session(self):
        return self.headers.get("mcp-session-id")

    @property
    def auth(self):
        return self.headers.get("authorization")


class Box:
    def __init__(self, cert, *, api_key, tools=None, json_responses=False, host="127.0.0.1", **faults):
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(cert[0], cert[1])
        self.api_key = api_key
        self.tools = DEVICE_TOOLS if tools is None else tools
        self.json_responses = json_responses
        self.faults = faults
        self.requests = []       # every HTTP request that reached the endpoint
        self.executed = []       # (tool, arguments) of every tools/call the box carried out
        self.plaintext = 0       # application bytes received after a TLS handshake
        self.sessions = set()
        self.initializations = 0
        self.lock = threading.Lock()
        self.ids = itertools.count(1)
        self.listener = socket.create_server((host, 0), family=socket.AF_INET6 if ":" in host else socket.AF_INET)
        self.port = self.listener.getsockname()[1]
        self.url = f"https://{f'[{host}]' if ':' in host else host}:{self.port}/api/mcp"
        self.running = True
        threading.Thread(target=self._accept, daemon=True).start()

    def methods(self):
        with self.lock:
            return [(r.method, r.rpc) for r in self.requests]

    def restart(self):
        with self.lock:
            self.sessions.clear()

    def stop(self):
        # shutdown() wakes the accept() blocked in another thread; close() alone leaves it listening.
        self.running = False
        try:
            self.listener.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.listener.close()

    def _accept(self):
        while self.running:
            try:
                raw, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._connection, args=(raw,), daemon=True).start()

    def _connection(self, raw):
        try:
            conn = self.context.wrap_socket(raw, server_side=True)
        except OSError:
            raw.close()
            return
        try:
            request = self._read(conn)
            if request is not None:
                self._respond(conn, request)
        except OSError:
            pass
        finally:
            conn.close()

    def _recv(self, conn):
        chunk = conn.recv(65536)
        with self.lock:
            self.plaintext += len(chunk)
        return chunk

    def _read(self, conn):
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = self._recv(conn)
            if not chunk:
                return None
            data += chunk
        head, _, body = data.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        method, path = lines[0].split(" ")[:2]
        headers = {}
        for line in lines[1:]:
            name, _, value = line.partition(":")
            headers[name.strip().lower()] = value.strip()
        length = int(headers.get("content-length", 0))
        while len(body) < length:
            chunk = self._recv(conn)
            if not chunk:
                return None
            body += chunk
        return Request(method, path, headers, body.decode())

    def _send(self, conn, status, headers=(), body=b"", chunked=False):
        lines = [f"HTTP/1.1 {status} {REASONS.get(status, 'Status')}", *(f"{k}: {v}" for k, v in headers),
                 "Transfer-Encoding: chunked" if chunked else f"Content-Length: {len(body)}", "Connection: close"]
        head = ("\r\n".join(lines) + "\r\n\r\n").encode()
        if chunked:
            body = (b"%x\r\n" % len(body)) + body + b"\r\n0\r\n\r\n" if body else b"0\r\n\r\n"
        conn.sendall(head + body)

    def _text(self, conn, status, text):
        self._send(conn, status, [("Content-Type", "text/plain; charset=utf-8")], (text + "\n").encode())

    def _json(self, conn, status, value):
        self._send(conn, status, [("Content-Type", "application/json; charset=utf-8")], json.dumps(value).encode())

    def _answer(self, conn, rid, outcome, headers=(), before=(), after=()):
        self._deliver(conn, {"jsonrpc": "2.0", "id": rid, **outcome}, headers, before, after)

    def _deliver(self, conn, message, headers=(), before=(), after=()):
        # A str message is sent as it is: JSON the SDK would never write.
        data = message if isinstance(message, str) else json.dumps(message)
        if self.json_responses:
            self._send(conn, 200, [("Content-Type", "application/json"), *headers], data.encode())
            return
        events = "".join(f"event: message\ndata: {event}\n\n" for event in (*map(json.dumps, before), data, *map(json.dumps, after)))
        self._send(conn, 200, [("Content-Type", "text/event-stream"), ("Cache-Control", "no-cache, no-transform"),
                               *headers], events.encode(), chunked=True)

    def _drip(self, conn):
        # Headers, then an SSE keep-alive every 100 ms and never the answer.
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            conn.sendall(b"%x\r\n: keep-alive\n\n\r\n" % len(b": keep-alive\n\n"))
            time.sleep(0.1)

    def _fail_body(self, conn, rid, session, how):
        # The headers, with the session, and then a body that never arrives whole: "cut" closes the connection
        # halfway through the answer (short of Content-Length, or inside an SSE chunk), "huge" sends more than
        # the bridge reads, "drip" sends SSE keep-alives and never the answer.
        if how == "drip":
            conn.sendall(f"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nMcp-Session-Id: {session}\r\n"
                         "Transfer-Encoding: chunked\r\n\r\n".encode())
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                conn.sendall(b"%x\r\n: keep-alive\n\n\r\n" % len(b": keep-alive\n\n"))
                time.sleep(0.1)
            return None
        padding = "x" * (9 * 1024 * 1024) if how == "huge" else ""
        data = json.dumps({"jsonrpc": "2.0", "id": rid, "result": {
            "capabilities": {"tools": {"listChanged": True}}, "protocolVersion": "2025-03-26",
            "serverInfo": {"name": "nanokvm-remote-control", "version": "v1.0.0"}, "padding": padding}})
        if self.json_responses:
            body = data.encode()
            head = ["Content-Type: application/json", f"Content-Length: {len(body)}"]
        else:
            event = f"event: message\ndata: {data}\n\n".encode()
            body = (b"%x\r\n" % len(event)) + event + b"\r\n0\r\n\r\n"
            head = ["Content-Type: text/event-stream", "Transfer-Encoding: chunked"]
        if how == "cut":
            body = body[:len(body) // 2]
        conn.sendall(("\r\n".join(["HTTP/1.1 200 OK", *head, f"Mcp-Session-Id: {session}", "Connection: close"])
                      + "\r\n\r\n").encode() + body)
        return None

    def _respond(self, conn, req):
        with self.lock:
            self.requests.append(req)
        faults = self.faults
        if faults.get("redirect_to"):
            return self._send(conn, 302, [("Location", faults["redirect_to"])])
        if faults.get("status"):
            return self._text(conn, faults["status"], "failure")
        if faults.get("no_route"):
            return self._text(conn, 404, "404 page not found")
        if faults.get("mcp_disabled"):
            return self._json(conn, 403, {"error": "MCP service is disabled"})
        auth = req.auth or ""
        token = auth[len("Bearer "):].strip() if auth.startswith("Bearer ") else ""
        if not token or token != self.api_key:
            return self._json(conn, 401, {"error": "invalid MCP API key"})
        if req.method == "POST" and req.headers.get("content-type", "").split(";")[0].strip() != "application/json":
            return self._text(conn, 415, "Content-Type must be 'application/json'")
        accepted = {part.split(";")[0].strip().lower() for part in req.headers.get("accept", "").split(",")}
        if req.method == "POST" and not (accepted & {"application/json", "application/*", "*/*"}
                                         and accepted & {"text/event-stream", "text/*", "*/*"}):
            return self._text(conn, 400, "Accept must contain both 'application/json' and 'text/event-stream'")
        if req.rpc == "tools/call" and faults.get("expire", 0) > 0:
            faults["expire"] -= 1
            self.restart()
        session = req.session
        with self.lock:
            known = session in self.sessions
        if session and not known:
            return self._text(conn, 404, "session not found")
        if req.method == "DELETE":
            if faults.get("hang_delete"):
                time.sleep(30)
                return None
            if not session:
                return self._text(conn, 400, "Bad Request: DELETE requires an Mcp-Session-Id header")
            with self.lock:
                self.sessions.discard(session)
            return self._send(conn, 204)
        if req.method != "POST":
            return self._send(conn, 405, [("Allow", "GET, POST, DELETE")])
        message = req.message
        if "id" not in message:
            if faults.get("fail_initialized") and message.get("method") == "notifications/initialized":
                return self._text(conn, 500, "failure")
            return self._send(conn, 202)
        rid, method, params = message["id"], message.get("method"), message.get("params") or {}
        if method == "initialize":
            session = f"session-{next(self.ids)}"
            with self.lock:
                self.sessions.add(session)
                self.initializations += 1
            if faults.get("init_envelope") is not None:
                # The SDK sets the session header before the answer is known. Unlike go-sdk, which closes a
                # session whose initialize failed, the mock keeps it. A str is sent as it is.
                envelope = faults["init_envelope"]
                return self._deliver(conn, envelope if isinstance(envelope, str) else {"id": rid, **envelope},
                                     [("Mcp-Session-Id", session)])
            if faults.get("init_failure"):
                return self._fail_body(conn, rid, session, faults["init_failure"])
            return self._answer(conn, rid, {"result": {
                "capabilities": {"tools": {"listChanged": True}}, "protocolVersion": "2025-03-26",
                "serverInfo": {"name": "nanokvm-remote-control", "version": "v1.0.0"}}}, [("Mcp-Session-Id", session)])
        if not session:
            return self._answer(conn, rid, {"error": {
                "code": 0, "message": f'method "{method}" is invalid during session initialization'}})
        if method == "ping":
            return self._answer(conn, rid, {"result": {}})
        if method == "tools/list":
            return self._answer(conn, rid, {"result": {"tools": self.tools}})
        if method != "tools/call":
            return self._answer(conn, rid, {"error": {"code": -32601, "message": "method not found"}})
        name, arguments = params.get("name"), params.get("arguments")
        if faults.get("drip"):
            return self._drip(conn)
        if faults.get("empty_stream"):
            # The SDK's reply when the session closes under a call: headers set, nothing written.
            return self._send(conn, 200, [("Content-Type", "text/event-stream")])
        if name not in {tool["name"] for tool in self.tools}:
            return self._answer(conn, rid, {"error": {"code": -32602, "message": f'unknown tool "{name}"'}})
        with self.lock:
            self.executed.append((name, arguments))
        if faults.get("envelope") is not None:
            # In place of the answer: a dict gets the call's id and nothing else, a str is sent as it is.
            envelope = faults["envelope"]
            return self._deliver(conn, envelope if isinstance(envelope, str) else {"id": rid, **envelope})
        if faults.get("rpc_error"):
            return self._answer(conn, rid, {"error": faults["rpc_error"]})
        if faults.get("huge"):
            result = {"content": [{"type": "text", "text": "x" * (9 * 1024 * 1024)}]}
        elif name == "screenshot":
            result = {"content": [IMAGE], "structuredContent": {"ok": True, "width": 1920, "height": 1080}}
        else:
            result = {"content": [{"type": "text", "text": '{"ok":true}'}], "structuredContent": {"ok": True}}
        if faults.get("wrong_id"):
            rid += 1000
        before = [{"jsonrpc": "2.0", "id": rid, "method": "roots/list"}] if faults.get("request_first") else []
        after = [{"jsonrpc": "2.0", "id": rid, **faults["second_answer"]}] if faults.get("second_answer") else []
        return self._answer(conn, rid, {"result": result}, before=before, after=after)


class SilentBox:
    """Accepts TCP and never answers TLS."""

    def __init__(self):
        self.held = []
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        self.url = f"https://127.0.0.1:{self.port}/api/mcp"
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                raw, _ = self.listener.accept()
            except OSError:
                return
            self.held.append(raw)

    def stop(self):
        self.listener.close()
        for raw in self.held:
            raw.close()
