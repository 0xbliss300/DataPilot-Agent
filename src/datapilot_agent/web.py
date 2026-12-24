"""本机聊天页面。只接受自然语言问题，复用 Agent 的受限执行链路。"""
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from threading import Lock
from time import perf_counter
from uuid import uuid4

import httpx

from .qa import ChatSession
from .agents.main_agent import MainAgent, SalesTool
from .agents.user_proxy import UserProxyAgent
from .resource.sqlite_db import SQLiteResource

STATIC = Path(__file__).with_name("web_static")
ASSETS = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"),
          "/app.js": ("app.js", "text/javascript")}


class Conversations:
    """单卡串行请求，最多保留 32 个会话的追问上下文。"""

    def __init__(self, client, db, main_factory=None, *, trace_path=None, request_timeout=None, clock=None):
        if client.provider != "local":
            raise ValueError("网页仅使用本地 SQL 模型，请设置 LLM_PROVIDER=local")
        self.client, self.db, self.main_factory = client, db, main_factory
        self.trace_path = trace_path
        self.request_timeout = request_timeout
        self.clock = clock
        self.sessions = OrderedDict()
        self.lock = Lock()

    def main_client(self):
        """只读取本地配置，不向外部服务发送探活请求。"""
        try:
            return self.main_factory() if self.main_factory else None
        except (ValueError, httpx.InvalidURL):
            return None

    def ask(self, sid, question, dual=False, notify=None):
        """会话创建时锁定模式，避免将本地历史意外发给外部服务。"""
        with self.lock:
            if sid and sid not in self.sessions:
                return {"error": "会话已过期，请新建对话。"}
            if not sid:
                main = self.main_client() if dual else None
                if dual and not main:
                    return {"error": "请先配置支持工具调用的 OPENAI_* 接口。"}
                sid = uuid4().hex
                session = ChatSession(
                    self.client,
                    SQLiteResource(self.db),
                    request_timeout=self.request_timeout,
                    clock=self.clock,
                )
                self.sessions[sid] = (
                    session,
                    MainAgent(main, session, request_timeout=self.request_timeout, clock=self.clock) if main else None,
                )
                if len(self.sessions) > 32:
                    self.sessions.popitem(last=False)
            self.sessions.move_to_end(sid)
            session, agent = self.sessions[sid]
            if dual != bool(agent):
                return {"error": "切换模式请新建对话。"}
            events = []
            start = perf_counter()

            def emit(name, detail):
                event = dict(name=name, detail=detail, seconds=round(perf_counter() - start, 2))
                events.append(event)
                if notify:
                    notify({"event": event})

            try:
                if agent:
                    result = UserProxyAgent(agent).receive((question, emit))
                else:
                    result = SalesTool(session, emit).receive(question)
                    result["main_calls"] = 0
                return dict(result, session=sid, events=events, elapsed=round(perf_counter() - start, 2))
            finally:
                if self.trace_path is not None:
                    session.tracer.release(self.trace_path)


def make_server(client, db, port=7860, main_factory=None, *, trace_path=None):
    """绑定回环接口，限制 Host 和来源，拒绝跨站调用。"""
    chats = Conversations(client, db, main_factory, trace_path=trace_path)

    class Handler(BaseHTTPRequestHandler):
        def send(self, value, status=200, mime="application/json"):
            data = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def allowed(self):
            host = f"127.0.0.1:{self.server.server_port}"
            return (self.headers.get("Host") == host and
                    self.headers.get("Origin", "http://" + host) == "http://" + host)

        def do_GET(self):
            if not self.allowed():
                return self.send({}, 403)
            if self.path in ASSETS:
                name, mime = ASSETS[self.path]
                return self.send((STATIC / name).read_bytes(), mime=mime)
            if self.path == "/api/status":
                try:
                    with httpx.Client(timeout=3, trust_env=False) as http:
                        data = http.get(client.base + "/models").raise_for_status().json()
                    online = any(item["id"] == client.model for item in data["data"])
                except (httpx.HTTPError, ValueError, KeyError, TypeError):
                    online = False
                main = chats.main_client()
                return self.send(dict(model=client.model, online=online, main=main.model if main else None))
            self.send({}, 404)

        def do_POST(self):
            if not self.allowed() or self.path != "/api/chat":
                return self.send({}, 403)
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 8192 or self.headers.get_content_type() != "application/json":
                    raise ValueError
                body = json.loads(self.rfile.read(size))
                q, sid = body["question"], body.get("session", "")
                dual = body.get("dual", False)
                if type(dual) is not bool:
                    raise ValueError
                if not isinstance(q, str) or not 1 <= len(q.strip()) <= 1000 or not isinstance(sid, str):
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                return self.send({"error": "请输入 1 至 1000 字的问题。"}, 400)
            if self.headers.get("Accept") != "application/x-ndjson":
                return self.send(chats.ask(sid, q.strip(), dual))
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

            def notify(value):
                self.wfile.write((json.dumps(value, ensure_ascii=False) + "\n").encode())

            try:
                notify({"result": chats.ask(sid, q.strip(), dual, notify)})
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
