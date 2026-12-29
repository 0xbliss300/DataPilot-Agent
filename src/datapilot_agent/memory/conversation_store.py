"""本机单用户 Web 历史。请求开始先占位，完成后一次性提交展示数据与确认条件。"""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from .snapshot_codec import clean, decode_report, encode_report, encode_state, presentation

_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY);
INSERT OR IGNORE INTO schema_migrations VALUES(1);
CREATE TABLE IF NOT EXISTS conversations(
 session TEXT PRIMARY KEY, title TEXT NOT NULL, dual INTEGER NOT NULL,
 dataset TEXT NOT NULL, snapshot TEXT NOT NULL, permission TEXT NOT NULL,
 created TEXT NOT NULL, updated TEXT NOT NULL, reset_after INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS by_time ON conversations(dataset, permission, updated DESC);
CREATE TABLE IF NOT EXISTS conversation_turns(
 id INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT NOT NULL REFERENCES conversations ON DELETE CASCADE,
 question TEXT NOT NULL, status TEXT NOT NULL, created TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS by_session ON conversation_turns(session,id);
CREATE TABLE IF NOT EXISTS business_snapshots(
 session TEXT PRIMARY KEY REFERENCES conversations ON DELETE CASCADE, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS result_snapshots(
 turn INTEGER PRIMARY KEY REFERENCES conversation_turns ON DELETE CASCADE, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS report_snapshots(
 report_id TEXT PRIMARY KEY, turn INTEGER UNIQUE REFERENCES conversation_turns ON DELETE CASCADE,
 payload TEXT NOT NULL);
PRAGMA user_version=1;
COMMIT;
"""


def now():
    return datetime.now(timezone.utc).isoformat()


class ConversationStore:
    def __init__(self, path, dataset):
        self.path, self.dataset = Path(path), dataset
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if tables and "schema_migrations" not in tables or db.execute("PRAGMA user_version").fetchone()[0] > 1:
                raise ValueError("请选择独立且版本兼容的会话数据库")
            db.executescript(_SCHEMA)
            db.execute("UPDATE conversation_turns SET status='INTERRUPTED' WHERE status='RUNNING'")

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path, timeout=3)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            yield db

    def create(self, dual, versions, title="新对话"):
        """创建独立会话。业务版本只能来自服务端。"""
        sid, stamp = uuid4().hex, now()
        with self.connect() as db:
            db.execute("INSERT INTO conversations VALUES(?,?,?,?,?,?,?,?,0)",
                       (sid, clean(title)[:48], dual, self.dataset, *versions, stamp, stamp))
        return sid

    def listing(self, versions, q, offset, limit):
        with self.connect() as db:
            rows = db.execute("""SELECT session,title,dual,updated,created,snapshot<>? AS stale
                FROM conversations WHERE dataset=? AND permission=? AND instr(lower(title),lower(?))>0
                ORDER BY updated DESC,session LIMIT ? OFFSET ?""",
                (versions[0], self.dataset, versions[1], q, limit+1, offset)).fetchall()
        return dict(items=[dict(r, dual=bool(r["dual"]), stale=bool(r["stale"])) for r in rows[:limit]],
                    more=len(rows)>limit)

    def info(self, sid, versions):
        with self.connect() as db:
            row = db.execute("""SELECT session,title,dual,created,updated,reset_after,snapshot<>? AS stale,
                reset_after>0 AND NOT EXISTS(SELECT 1 FROM conversation_turns t
                WHERE t.session=conversations.session AND t.id>reset_after) AS reset
                FROM conversations WHERE session=? AND dataset=? AND permission=?""",
                (versions[0], sid, self.dataset, versions[1])).fetchone()
        if not row:
            raise LookupError("会话不存在或授权已变化")
        return dict(row, dual=bool(row["dual"]), stale=bool(row["stale"]))

    def start(self, sid, question):
        """在调用模型之前落盘，崩溃时可识别未完成轮次。"""
        with self.connect() as db:
            return db.execute("""INSERT INTO conversation_turns(session,question,status,created)
                VALUES(?,?,'RUNNING',?)""", (sid, clean(question), now())).lastrowid

    def finish(self, sid, turn, result, state, report, *, local_only):
        doc = presentation(result, report is not None)
        doc["local_only"] = local_only
        status = doc.get("reason") or "SUCCESS"
        with self.connect() as db:
            db.execute("UPDATE conversations SET updated=? WHERE session=?", (now(), sid))
            db.execute("UPDATE conversation_turns SET status=? WHERE id=? AND session=?", (status, turn, sid))
            db.execute("INSERT INTO result_snapshots VALUES(?,?)", (turn, json.dumps(doc, ensure_ascii=False)))
            db.execute("INSERT OR REPLACE INTO business_snapshots VALUES(?,?)", (sid, encode_state(state)))
            if report:
                db.execute("INSERT INTO report_snapshots VALUES(?,?,?)", (report.id, turn, encode_report(report)))

    def interrupt(self, turn):
        with self.connect() as db:
            db.execute("UPDATE conversation_turns SET status='INTERRUPTED' WHERE id=? AND status='RUNNING'", (turn,))

    def turns(self, sid, after=0, recent=False):
        """读取展示历史，恢复模型上下文时只加载最近二十轮。"""
        with self.connect() as db:
            rows = db.execute("""SELECT t.question,t.status,r.payload FROM conversation_turns t
                LEFT JOIN result_snapshots r ON r.turn=t.id WHERE t.session=? AND t.id>?
                ORDER BY t.id DESC LIMIT ?""", (sid, after, 20 if recent else -1)).fetchall()
        turns = []
        for row in reversed(rows):
            if row["payload"]:
                data = json.loads(row["payload"])
                if not isinstance(data, dict) or data.get("session") != sid:
                    raise ValueError("历史快照损坏")
            else:
                data = dict(error="上次执行中断，请重新提问。" if row["status"]!="RUNNING" else "正在处理…",
                            reason=row["status"], session=sid)
            turns.append(dict(q=row["question"], data=data, events=[]))
        return turns

    def state(self, sid):
        with self.connect() as db:
            row = db.execute("SELECT payload FROM business_snapshots WHERE session=?", (sid,)).fetchone()
            return row[0] if row else "null"

    def report(self, sid, key, permission):
        with self.connect() as db:
            row = db.execute("""SELECT r.payload FROM report_snapshots r JOIN conversation_turns t ON t.id=r.turn
                JOIN conversations c ON c.session=t.session
                WHERE t.session=? AND r.report_id=? AND c.dataset=? AND c.permission=?""",
                (sid, key, self.dataset, permission)).fetchone()
        return decode_report(row[0]) if row else None

    def change(self, sid, action, title=None):
        """调用方在同一会话锁内校验授权。重置划分模型上下文边界，不删除展示历史。"""
        with self.connect() as db:
            if action == "delete":
                db.execute("DELETE FROM conversations WHERE session=?", (sid,))
            elif action == "reset":
                db.execute("DELETE FROM business_snapshots WHERE session=?", (sid,))
                db.execute("""UPDATE conversations SET updated=?,reset_after=(
                    SELECT coalesce(max(id),0) FROM conversation_turns WHERE session=?) WHERE session=?""",
                    (now(), sid, sid))
            elif action == "rename":
                db.execute("UPDATE conversations SET title=?,updated=? WHERE session=?", (clean(title), now(), sid))
