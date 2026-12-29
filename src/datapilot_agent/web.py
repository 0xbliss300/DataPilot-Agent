"""本机聊天页面。只接受自然语言问题，复用 Agent 的受限执行链路。"""
from collections import OrderedDict
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sqlite3
from pathlib import Path
from threading import Lock, TIMEOUT_MAX
from time import monotonic, perf_counter
from uuid import uuid4
from urllib.parse import quote

from .reporting import MIME, build_report, export, markdown

import httpx

from .qa import ChatSession
from .core.config import PersistenceConfig
from .memory.conversation_store import ConversationStore
from .memory.snapshot_codec import identity, restore_state
from .history_api import ROUTE, drill_options, drill_question, history_request
from .visualization import build
from .core.budget import TimeBudget
from .core.middleware import request_span
from .tracer.tracer import Tracer
from .agents.main_agent import MainAgent, SalesTool
from .agents.user_proxy import UserProxyAgent
from .resource.sqlite_db import SQLiteResource

STATIC = Path(__file__).with_name("web_static")
ASSETS = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"),
          "/marked.umd.js": ("marked.umd.js", "text/javascript"),
          "/charts.css": ("charts.css", "text/css"),
          "/charts.js": ("charts.js", "text/javascript"),
          "/echarts.min.js": ("echarts.min.js", "text/javascript"),
          "/history.js": ("history.js", "text/javascript"),
          "/history.css": ("history.css", "text/css"),
          "/progress.js": ("progress.js", "text/javascript"),
          "/drilldown.js": ("drilldown.js", "text/javascript"),
          "/reports.js": ("reports.js", "text/javascript"),
          "/reports.css": ("reports.css", "text/css"),
          "/app.js": ("app.js", "text/javascript")}


def _web_query(result):
    """在 HTTP 边界保留现有 JSON 表格、调用明细和统计字段。"""
    table = None if result.table is None else dict(columns=result.table.columns, rows=result.text_rows())
    extra = {}
    if result.step_id:
        extra["step"] = dict(id=result.step_id, depends_on=result.depends_on,
                             expected=result.expected_output, status=result.reason)
    if result.steps:
        extra["steps"] = [_web_query(step) for step in result.steps]
    drill = drill_options(result)
    if drill:
        extra["drill"] = drill
    extra["verified"] = result.verified
    payload = build(result)
    if payload:
        extra["visualization"] = payload
    return dict(**extra, question=result.question, reply=result.reply, reason=result.reason, table=table,
                attempts=list(result.attempts), source=result.source, calls=result.calls,
                executions=result.executions, probe_calls=result.probe_calls, cache_hits=result.cache_hits,
                elapsed=result.elapsed)


class Conversations:
    """单卡串行请求，按需从独立历史库恢复内存活跃会话。"""

    def __init__(self, client, db, main_factory=None, *, trace_path=None, request_timeout=None, clock=None,
                 config=None, reference_date=None, timezone="Asia/Shanghai", dataset="demo",
                 history_path=None, persistence=None):
        from .verification.commerce_reference import OfflineAnalysis
        if client.provider != "local" and not (dataset == "commerce" and isinstance(client, OfflineAnalysis)):
            raise ValueError("网页仅使用本地 SQL 模型，请设置 LLM_PROVIDER=local")
        self.client, self.db, self.main_factory = client, db, main_factory
        self.trace_path = trace_path
        self.dataset = dataset
        self.config = config
        self.reference_date, self.timezone = reference_date, timezone
        self.request_timeout = (config.request_timeout if config else 120.0) if request_timeout is None else request_timeout
        self.clock = clock or monotonic
        # 未入场请求没有会话，单独保留排队失败记录以便写入失败后重试。
        self.queue_tracer = Tracer(client.provider, clock=self.clock)
        self.sessions = OrderedDict()
        self.lock = Lock()
        self.reports = OrderedDict()
        self.report_lock = Lock()
        self.persistence = persistence or PersistenceConfig()
        self.store = None
        if history_path and self.persistence.enabled:
            path = Path(history_path).resolve()
            if path == Path(db).resolve() or path.exists() and path.samefile(db):
                raise ValueError("历史库不能与业务库共用文件")
            self.store = ConversationStore(path, dataset)
            self.version_session = self.new_session()

    def new_session(self):
        limits = self.config.execution if self.config else None
        db = (SQLiteResource(self.db, dataset=self.dataset, timeout_seconds=limits.sql_timeout, max_rows=limits.max_rows)
              if limits else SQLiteResource(self.db, dataset=self.dataset))
        return ChatSession(self.client, db, config=self.config, reference_date=self.reference_date,
                           timezone=self.timezone, request_timeout=self.request_timeout, clock=self.clock)

    def versions(self):
        try:
            return identity(self.version_session)
        except RuntimeError as exc:
            raise OSError("无法核对业务库版本") from exc

    def detail(self, sid):
        """历史查看不创建模型客户端，数据版本变化只允许查看。"""
        info = self.store.info(sid, self.versions())
        try:
            return dict(info, turns=self.store.turns(sid))
        except (ValueError, TypeError) as exc:
            raise RuntimeError("历史快照损坏") from exc

    def evict(self, sid, reports=True):
        self.sessions.pop(sid, None)
        if reports:
            with self.report_lock:
                for key in list(self.reports):
                    if key[0] == sid:
                        del self.reports[key]

    def report(self, sid, key):
        """先核对会话归属，缓存淘汰时从本地快照重建。"""
        versions = self.versions() if self.store else None
        if self.store:
            try:
                self.store.info(sid, versions)
            except LookupError:
                return None
        with self.report_lock:
            found = self.reports.get((sid,key))
        if not found and self.store and self.persistence.save_reports:
            found = self.store.report(sid, key, versions[1])
        return found

    def restore(self, session, info):
        sid = info["session"]
        state = restore_state(self.store.state(sid), session)
        turns = self.store.turns(sid, info["reset_after"], recent=True)
        # 本地对话绝不加入双模型提示。失败或中断的消息也不恢复到提示中。
        messages = (dict(question=t["q"], reply=t["data"].get("reply",""),
                         status=t["data"].get("reason","SUCCESS"), local=not info["dual"] or t["data"].get("local_only", True))
                    for t in turns if "error" not in t["data"])
        session.memory.restore(session.conv_id, state, messages)

    def main_client(self):
        """只读取本地配置，不向外部服务发送探活请求。"""
        try:
            return self.main_factory() if self.main_factory else None
        except (ValueError, httpx.InvalidURL):
            return None

    def ask(self, sid, question, dual=False, notify=None):
        """会话创建时锁定模式，避免将本地历史意外发给外部服务。"""
        # 从排队开始计时。超时的请求不会创建会话或占用模型。
        start = perf_counter()
        budget = TimeBudget.create(self.request_timeout, now=self.clock())
        acquired = False
        try:
            acquired = self.lock.acquire(timeout=min(TIMEOUT_MAX, budget.check(self.clock())))
            budget = replace(budget, queue_ended_at=self.clock())
            budget.check(budget.queue_ended_at)
            if not acquired:
                raise TimeoutError
        except TimeoutError:
            if acquired:
                self.lock.release()
            # 不读写未持锁会话，也不将浏览器传入的 sid 当作可信追踪标识。
            if budget.queue_ended_at is None:
                budget = replace(budget, queue_ended_at=self.clock())
            rid = uuid4().hex
            with request_span(self.queue_tracer, rid, budget, agent="Web", root_request_id=rid,
                              deadline=budget.deadline, queue_timeout=True):
                pass
            if self.trace_path is not None:
                self.queue_tracer.release(self.trace_path)
            return {"error": "请求排队超时，请重试。", "reason": "TIMEOUT"}
        try:
            info = None
            try:
                versions = self.versions() if self.store else None
            except OSError:
                return {"error":"暂时无法读取业务数据库，请检查数据文件后重试。", "reason":"DATA_UNAVAILABLE"}
            if sid and self.store:
                try:
                    info = self.store.info(sid, versions)
                except LookupError:
                    return {"error": "会话已删除或不可访问，请新建对话。"}
                if info["stale"]:
                    return {"error":"数据版本已变化，请新建会话重新查询。", "stale":True}
                if info["dual"] != dual:
                    return {"error":"切换模式请新建对话。"}
            elif sid and sid not in self.sessions:
                return {"error": "会话已过期，请新建对话。"}
            if not sid or sid not in self.sessions:
                if dual and self.client.provider == "templates":
                    return {"error": "内置分析模式请使用本地查询。"}
                main = self.main_client() if dual else None
                if dual and not main:
                    return {"error": "请先配置支持工具调用的 OPENAI_* 接口。"}
                session = self.new_session()
                if info:
                    self.restore(session, info)
                else:
                    sid = self.store.create(dual, versions, question) if self.store else uuid4().hex
                self.sessions[sid] = (
                    session,
                    MainAgent(main, session, request_timeout=self.request_timeout, clock=self.clock) if main else None,
                )
                if len(self.sessions) > self.persistence.max_active_sessions:
                    self.evict(next(iter(self.sessions)))
            self.sessions.move_to_end(sid)
            session, agent = self.sessions[sid]
            if dual != bool(agent):
                return {"error": "切换模式请新建对话。"}
            turn = self.store.start(sid, question) if self.store else None
            events = []

            def emit(name, detail):
                event = dict(name=name, detail=detail, seconds=round(perf_counter() - start, 2))
                events.append(event)
                if notify:
                    notify({"event": event})

            try:
                budget.check(self.clock())
                if agent:
                    result = UserProxyAgent(agent).receive((question, emit, budget))
                    items = result["tools"]
                    result["tools"] = [_web_query(item) for item in result["tools"]]
                else:
                    items = [SalesTool(session, emit, budget=budget).receive(question)]
                    result = _web_query(items[0])
                    result["main_calls"] = 0
                # 单模型和双模型直查的本地轮次只能用于展示与业务条件恢复。
                turns = session.memory.conversation.recent_turns(session.conv_id)
                local_only = not agent or not turns or turns[-1].local or turns[-1].question != question
                traces = session.tracer.summaries
                usage = traces[-1] if traces else {}
                result["usage"] = {k: usage.get(k) if usage.get("total_model_calls") else None
                                   for k in ("input_tokens","output_tokens","total_tokens")}
                result["retries"] = sum(max(0, sum(not a.get("verification") for a in item.attempts)-1)
                                        for item in items)
                result.setdefault("reason", usage.get("stop_reason") or "SUCCESS")
                result.setdefault("verified", bool(items) and all(i.verified for i in items))
                report = build_report(question, items, result["reason"])
                if report:
                    with self.report_lock:
                        self.reports[sid, report.id] = report
                        if len(self.reports) > 128:
                            self.reports.popitem(last=False)
                    result.update(report_id=report.id, report_title=report.title,
                                  report_missing=report.missing, report_tables=len(report.tables))
                result.update(session=sid, events=events, elapsed=round(perf_counter() - start, 2))
                if self.store:
                    state = session.memory.business.snapshot(session.conv_id).confirmation
                    self.store.finish(sid, turn, result, state, report if self.persistence.save_reports else None,
                                      local_only=local_only)
                    turn = None
                return result
            finally:
                if turn is not None:
                    self.evict(sid)
                    self.store.interrupt(turn)
                if self.trace_path is not None:
                    session.tracer.release(self.trace_path)
        except TimeoutError:
            return {"error": "请求超时，请重试。", "session": sid, "reason": "TIMEOUT"}
        except (sqlite3.Error, OSError, ValueError, KeyError, TypeError):
            if not self.store:
                raise
            self.evict(sid)
            return {"error": "会话读取或保存失败，请检查本地历史文件。", "reason": "STORAGE_ERROR"}
        finally:
            self.lock.release()


def make_server(client, db, port=7860, main_factory=None, *, trace_path=None, config=None, dataset="demo",
                history_path=None, persistence=None):
    """绑定回环接口，限制 Host 和来源，拒绝跨站调用。"""
    chats = Conversations(client, db, main_factory, trace_path=trace_path, config=config, dataset=dataset,
                          history_path=history_path, persistence=persistence)

    class Handler(BaseHTTPRequestHandler):
        def send(self, value, status=200, mime="application/json", filename=None):
            data = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", mime if filename else mime + "; charset=utf-8")
            if filename:
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(filename, safe=""))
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

        def do_PATCH(self):
            return history_request(self, chats)

        do_DELETE = do_PATCH

        def do_GET(self):
            if self.path.startswith(ROUTE):
                return history_request(self, chats)
            if not self.allowed():
                return self.send({}, 403)
            if self.path in ASSETS:
                name, mime = ASSETS[self.path]
                return self.send((STATIC / name).read_bytes(), mime=mime)
            if self.path == "/api/status":
                if client.provider == "templates":
                    return self.send(dict(model=client.model, online=True, main=None, offline=True))
                try:
                    with httpx.Client(timeout=3, trust_env=False) as http:
                        data = http.get(client.base + "/models").raise_for_status().json()
                    online = any(item["id"] == client.model for item in data["data"])
                except (httpx.HTTPError, ValueError, KeyError, TypeError):
                    online = False
                main = chats.main_client()
                return self.send(dict(model=client.model, online=online, main=main.model if main else None))
            self.send({}, 404)

        def report(self, body):
            preview = self.path.endswith("/preview")
            fields = {"session", "report_id"} if preview else {"session", "report_id", "format"}
            if (not isinstance(body, dict) or body.keys() != fields
                    or not all(isinstance(v, str) for v in body.values())
                    or not preview and body["format"] not in ("markdown", "csv", "xlsx")):
                return self.send({"error": "报告请求参数无效。"}, 400)
            # 只在查找快照时持锁，文件生成不占用问答队列。
            try:
                report = chats.report(body["session"], body["report_id"])
            except (sqlite3.Error, ValueError, TypeError, KeyError, RuntimeError):
                return self.send({"error":"历史报告不可用。"},500)
            if not report:
                return self.send({"error": "报告已过期，请重新分析。"}, 404)
            if preview:
                return self.send({"markdown": markdown(report)})
            try:
                name, data = export(report, body["format"])
            except (ValueError, OSError, ImportError):
                return self.send({"error": "报告生成失败，请检查导出依赖后重试。"}, 500)
            return self.send(data, mime=MIME[name.rsplit(".", 1)[1]], filename=name)

        def do_POST(self):
            if self.path.startswith(ROUTE):
                return history_request(self, chats)
            if not self.allowed() or self.path not in ("/api/chat", "/api/reports/preview", "/api/reports/export"):
                return self.send({}, 403)
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 8192 or self.headers.get_content_type() != "application/json":
                    raise ValueError
                body = json.loads(self.rfile.read(size))
                if self.path != "/api/chat":
                    return self.report(body)
                q, sid = body["question"], body.get("session", "")
                if "drill" in body:
                    if dataset != "commerce" or not sid:
                        raise ValueError
                    q = drill_question(body["drill"])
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
