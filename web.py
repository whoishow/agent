#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DeepSeek Agent 的本地 Web 工作台（仅标准库）。

启动：
    python agent.py
    python agent.py --port 9000 --no-open
    python agent.py --host 0.0.0.0 --port 8765 --no-open

Web 与终端共用 agent.py 的同一套工具、记忆、技能、子代理和后台任务。
浏览器界面在 web_ui.html；服务端负责多会话、流式事件、审批与文件浏览。
"""
import argparse
import base64
import contextlib
import hmac
import json
import mimetypes
import os
import queue
import re
import secrets
import sqlite3
import sys
import threading
import time
import uuid
import webbrowser
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import agent as A

PERMISSIONS = ("read-only", "workspace-write", "full-access")
PERMISSION_LABELS = {
    "read-only": "只读分析",
    "workspace-write": "工作区可写",
    "full-access": "完全访问",
}
MODEL_SUGGESTIONS = ["deepseek-flash", "deepseek-chat", "deepseek-reasoner"]
READ_ONLY_TOOLS = {
    "read", "list", "tree", "glob", "grep", "file_diff", "fetch", "now", "skill",
    "subagent", "task_list", "memory_list", "recall", "job_list", "job_output",
}
WRITE_PATH_ARGS = {
    "write": ("path",), "append": ("path",), "patch": ("path",), "edit": ("path",),
    "edit_lines": ("path",), "apply_patch": ("path",), "mkdir": ("path",),
    "delete": ("path",), "move": ("src", "dst"), "render": ("to_file",),
}
MAX_BODY_BYTES = 2 * 1024 * 1024
MAX_PREVIEW_BYTES = 2 * 1024 * 1024
MAX_PREVIEW_CHARS = 200000
APPROVAL_TIMEOUT = 600.0
IMAGE_MIMES = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
               "gif": "image/gif", "webp": "image/webp", "bmp": "image/bmp"}


def _now():
    return time.time()


def _default_settings():
    return {
        "default_model": A.MODEL,
        "default_permission": "workspace-write",
        "default_workspace": A.BASE,
        "max_rounds": int(A.MAX_ROUNDS),
        "max_tokens": int(A.MAX_TOKENS),
        "temperature": float(A.TEMPERATURE),
        "shell_timeout": int(A.SHELL_TIMEOUT),
    }


class Store:
    """SQLite 会话与设置存储。每次操作独立连接，线程安全。"""

    def __init__(self, home):
        self.home = os.path.abspath(home)
        os.makedirs(self.home, exist_ok=True)
        self.path = os.path.join(self.home, "agent_web.sqlite3")
        # 在第一次任务改写 agent 全局默认值之前锁定基线，之后缺省设置才不会被串改。
        self.defaults = _default_settings()
        self._init_db()

    def _connect(self):
        con = sqlite3.connect(self.path, timeout=20)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=8000")
        return con

    @contextlib.contextmanager
    def _db(self):
        con = self._connect()
        try:
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

    def _init_db(self):
        with self._db() as con:
            con.execute("""
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    workspace TEXT NOT NULL,
                    model TEXT NOT NULL,
                    permission TEXT NOT NULL,
                    created REAL NOT NULL,
                    updated REAL NOT NULL,
                    messages TEXT NOT NULL DEFAULT '[]',
                    pinned INTEGER NOT NULL DEFAULT 0,
                    archived INTEGER NOT NULL DEFAULT 0
                )
            """)
            con.execute("CREATE INDEX IF NOT EXISTS idx_sessions_updated ON sessions(updated DESC)")
            con.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")

    @staticmethod
    def _session(row, with_messages=False):
        try:
            messages = json.loads(row["messages"] or "[]")
        except Exception:
            messages = []
        if not isinstance(messages, list):
            messages = []
        out = {
            "id": row["id"], "title": row["title"], "workspace": row["workspace"],
            "model": row["model"], "permission": row["permission"],
            "created": row["created"], "updated": row["updated"],
            "pinned": bool(row["pinned"]), "archived": bool(row["archived"]),
            "message_count": len(messages),
        }
        preview = ""
        for m in reversed(messages):
            if m.get("role") == "assistant" and (m.get("content") or "").strip():
                preview = str(m.get("content") or "").strip()
                break
        out["preview"] = " ".join(preview.split())[:140]
        if with_messages:
            out["messages"] = messages
        return out

    def list_sessions(self, include_archived=False):
        with self._db() as con:
            sql = "SELECT * FROM sessions"
            if not include_archived:
                sql += " WHERE archived=0"
            sql += " ORDER BY pinned DESC, updated DESC"
            rows = con.execute(sql).fetchall()
        return [self._session(r) for r in rows]

    def create_session(self, title, workspace, model, permission):
        sid = uuid.uuid4().hex[:12]
        now = _now()
        with self._db() as con:
            con.execute(
                "INSERT INTO sessions(id,title,workspace,model,permission,created,updated,messages) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (sid, title, workspace, model, permission, now, now, "[]"))
        return self.get_session(sid)

    def get_session(self, sid, with_messages=True):
        with self._db() as con:
            row = con.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        return self._session(row, with_messages=with_messages) if row else None

    def update_session(self, sid, **fields):
        allowed = {"title", "workspace", "model", "permission", "messages", "pinned", "archived"}
        updates, values = [], []
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key == "messages":
                value = json.dumps(value, ensure_ascii=False)
            elif key in ("pinned", "archived"):
                value = 1 if value else 0
            updates.append(key + "=?")
            values.append(value)
        if not updates:
            return self.get_session(sid)
        updates.append("updated=?")
        values.append(_now())
        values.append(sid)
        with self._db() as con:
            con.execute("UPDATE sessions SET " + ", ".join(updates) + " WHERE id=?", values)
        return self.get_session(sid)

    def touch_session(self, sid):
        with self._db() as con:
            con.execute("UPDATE sessions SET updated=? WHERE id=?", (_now(), sid))

    def delete_session(self, sid):
        with self._db() as con:
            cur = con.execute("DELETE FROM sessions WHERE id=?", (sid,))
            return cur.rowcount > 0

    def get_settings(self):
        out = dict(self.defaults)
        with self._db() as con:
            rows = con.execute("SELECT key,value FROM settings").fetchall()
        for row in rows:
            try:
                out[row["key"]] = json.loads(row["value"])
            except Exception:
                pass
        return out

    def set_settings(self, updates):
        with self._db() as con:
            for key, value in updates.items():
                con.execute(
                    "INSERT INTO settings(key,value) VALUES(?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, json.dumps(value, ensure_ascii=False)))
        return self.get_settings()


class Run:
    """一次流式任务。事件写入内存日志，SSE 可随时从 seq 之后重放。"""

    def __init__(self, rid, session_id, user_text, workspace, model, permission):
        self.id = rid
        self.session_id = session_id
        self.user_text = user_text
        self.workspace = workspace
        self.model = model
        self.permission = permission
        self.created = _now()
        self.status = "queued"
        self.events = []
        self.cond = threading.Condition()
        self.finished = False
        self.stop_requested = False
        self.assistant_text = ""

    def emit(self, etype, **data):
        with self.cond:
            if self.finished:
                return None
            seq = len(self.events) + 1
            event = {"seq": seq, "type": etype, "ts": _now()}
            event.update(data)
            self.events.append(event)
            self.cond.notify_all()
            return seq

    def wait_events(self, after, timeout=15.0):
        with self.cond:
            self.cond.wait_for(lambda: len(self.events) > after or self.finished, timeout)
            return list(self.events[after:]), self.finished

    def finish(self):
        with self.cond:
            self.finished = True
            self.cond.notify_all()

    def public(self):
        with self.cond:
            return {"id": self.id, "session_id": self.session_id, "status": self.status,
                    "user_text": self.user_text, "created": self.created,
                    "last_seq": len(self.events), "finished": self.finished}


def _approval_copy(kind, detail):
    detail = detail if isinstance(detail, dict) else {}
    if kind == "dangerous_shell":
        title = "危险命令确认"
        summary = detail.get("purpose") or detail.get("reason") or "这条命令可能破坏系统或工作区"
        return title, summary, "high"
    if kind == "outside_write":
        return ("工作区外写入确认",
                f"工具 {detail.get('tool', '')} 将修改工作区之外的路径", "medium")
    if kind == "outside_cwd":
        return ("工作区外命令确认",
                f"命令将在工作区之外的目录执行：{detail.get('cwd', '')}", "medium")
    if kind == "delete":
        return ("删除确认", f"将删除 {detail.get('path', '')}；可回滚但请先确认", "high")
    return ("操作确认", str(detail.get("summary") or kind), "medium")


class RunManager:
    """全局串行执行队列：多个会话可排队，同一时刻只运行一个任务。"""

    def __init__(self, app):
        self.app = app
        self.runs = OrderedDict()
        self.by_session = {}
        self.approvals = {}
        self.lock = threading.RLock()
        self.current = None
        self.queue = queue.Queue()
        self.worker = threading.Thread(target=self._worker, name="agent-web-worker", daemon=True)
        self.worker.start()

    def _prune(self):
        if len(self.runs) <= 60:
            return
        for rid in list(self.runs):
            if len(self.runs) <= 60:
                break
            run = self.runs[rid]
            if run.finished:
                self.runs.pop(rid, None)

    def start(self, session_id, user_text):
        with self.lock:
            active = self.by_session.get(session_id)
            if active is not None and not active.finished:
                return None, active
            sess = self.app.store.get_session(session_id)
            if sess is None:
                return None, "missing"
            rid = uuid.uuid4().hex[:12]
            run = Run(rid, session_id, user_text, sess["workspace"], sess["model"], sess["permission"])
            self.runs[rid] = run
            self.by_session[session_id] = run
            self._prune()
        run.emit("run_state", status="queued")
        self.queue.put(rid)
        return run, None

    def active_for(self, session_id):
        with self.lock:
            run = self.by_session.get(session_id)
            if run is not None and not run.finished:
                return run.public()
        return None

    def get(self, rid):
        with self.lock:
            return self.runs.get(rid)

    def _request_approval(self, kind, detail):
        run = self.current
        if run is None or run.stop_requested:
            return False
        title, summary, severity = _approval_copy(kind, detail)
        aid = uuid.uuid4().hex[:12]
        waiter = {"event": threading.Event(), "decision": None, "run": run, "created": _now()}
        with self.lock:
            self.approvals[aid] = waiter
        run.emit("approval", approval_id=aid, kind=kind, title=title, summary=summary,
                 severity=severity, detail=detail)
        signaled = waiter["event"].wait(APPROVAL_TIMEOUT)
        decision = waiter["decision"] if signaled and waiter["decision"] else "timeout"
        with self.lock:
            self.approvals.pop(aid, None)
        run.emit("approval_resolved", approval_id=aid, decision=decision)
        return decision == "allow"

    def resolve_approval(self, aid, decision):
        if decision not in ("allow", "deny"):
            return False
        with self.lock:
            waiter = self.approvals.get(aid)
            if waiter is None or waiter["event"].is_set():
                return False
            waiter["decision"] = decision
            waiter["event"].set()
        return True

    def _deny_approvals(self, run):
        with self.lock:
            waiters = [w for w in self.approvals.values() if w["run"] is run and not w["event"].is_set()]
            for waiter in waiters:
                waiter["decision"] = "deny"
                waiter["event"].set()

    def stop(self, rid):
        run, terminal = None, None
        with self.lock:
            run = self.runs.get(rid)
            if run is None or run.finished:
                return False
            run.stop_requested = True
            if self.current is run:
                A.STOP_FLAG.set()
                self._deny_approvals(run)
            else:
                run.status = "stopped"
                terminal = "stopped"
                self.by_session.pop(run.session_id, None)
        if terminal:
            run.emit("run_state", status="stopped")
            run.emit("run_error", message="stopped")
            run.finish()
        return True

    def _path_inside(self, workspace, path):
        try:
            base = os.path.normcase(os.path.realpath(workspace))
            full = os.path.normcase(os.path.realpath(A._resolve(str(path))))
            return os.path.commonpath([base, full]) == base
        except Exception:
            return False

    def _guard(self, name, args):
        run = self.current
        if run is None:
            return None
        if run.permission == "read-only" and name not in READ_ONLY_TOOLS:
            return f"ERROR: permission denied: {name} is disabled in read-only mode"
        if run.permission == "full-access":
            return None
        paths = []
        for key in WRITE_PATH_ARGS.get(name, ()):
            value = args.get(key)
            if value:
                paths.append((key, str(value)))
        for key, value in paths:
            if not self._path_inside(run.workspace, value):
                if not self._request_approval("outside_write", {
                        "tool": name, "arg": key, "path": A._resolve(value),
                        "workspace": run.workspace}):
                    return f"ERROR: denied by user [outside workspace write: {value}]"
        if name == "delete":
            if not self._request_approval("delete", {
                    "tool": name, "path": A._resolve(str(args.get("path", ""))),
                    "recursive": bool(args.get("recursive")), "workspace": run.workspace}):
                return "ERROR: denied by user [delete]"
        if name == "shell":
            cwd = args.get("cwd")
            if cwd and not self._path_inside(run.workspace, str(cwd)):
                if not self._request_approval("outside_cwd", {
                        "tool": name, "cwd": A._resolve(str(cwd)), "workspace": run.workspace}):
                    return "ERROR: denied by user [shell cwd outside workspace]"
        return None

    @staticmethod
    def _title_from(text):
        one = " ".join(str(text or "").split())
        return (one[:30] + ("…" if len(one) > 30 else "")) if one else "新会话"

    def _execute(self, run):
        store = self.app.store
        sess = store.get_session(run.session_id)
        if sess is None:
            run.emit("run_error", message="会话不存在")
            return
        if not os.path.isdir(sess["workspace"]):
            run.emit("run_error", message=f"工作目录不存在：{sess['workspace']}")
            return
        settings = store.get_settings()
        run.status = "running"
        run.emit("run_state", status="running")
        A.STOP_FLAG.clear()
        A._set_base(sess["workspace"], move_pid=False)
        A.apply_config()
        A.MODEL = sess["model"] or settings["default_model"]
        A.MAX_ROUNDS = int(settings["max_rounds"])
        A.MAX_TOKENS = int(settings["max_tokens"])
        A.TEMPERATURE = float(settings["temperature"])
        A.SHELL_TIMEOUT = int(settings["shell_timeout"])
        A.API_KEY = self.app.current_api_key() or A.API_KEY
        A._APPROVAL_HOOK = self._request_approval
        A._TOOL_GUARD = self._guard
        history = A._normalize_history(sess.get("messages") or [])
        messages = [{"role": "system", "content": A.build_system_prompt()}] + history
        messages.append({"role": "user", "content": run.user_text})
        u0 = (A._usage["prompt"], A._usage["completion"], A._usage["calls"])
        t0 = _now()
        failed, error_message, got_done = False, "", False
        try:
            for ev, payload in A.run_task_events(messages, max_rounds=A.MAX_ROUNDS):
                if ev == "token":
                    run.assistant_text += payload.get("text", "")
                    run.emit("token", text=payload.get("text", ""))
                elif ev == "tool_start":
                    run.emit("tool_start", id=payload.get("id"), name=payload.get("name"),
                             args=payload.get("args") or {})
                elif ev == "tool_done":
                    run.emit("tool_done", id=payload.get("id"), name=payload.get("name"),
                             result=payload.get("result", ""), ok=bool(payload.get("ok")))
                elif ev == "done":
                    got_done = True
                    run.assistant_text = payload.get("content", "")
                elif ev == "error":
                    failed = True
                    error_message = str(payload.get("message") or "未知错误")
            if not got_done and not failed:
                failed, error_message = True, "没有收到模型回复"
        except Exception as e:
            failed, error_message = True, f"{type(e).__name__}: {e}"
        elapsed = _now() - t0
        usage = {
            "prompt": A._usage["prompt"] - u0[0],
            "completion": A._usage["completion"] - u0[1],
            "calls": A._usage["calls"] - u0[2],
        }
        if failed:
            run.status = "error"
            with self.lock:
                if self.by_session.get(run.session_id) is run:
                    self.by_session.pop(run.session_id, None)
            run.emit("run_error", message=error_message)
            return
        stored = A._prepare_stored_history(messages)
        title = sess["title"]
        if title in ("", "新会话", "New chat"):
            title = self._title_from(run.user_text)
        store.update_session(run.session_id, messages=stored, title=title)
        with self.lock:
            if self.by_session.get(run.session_id) is run:
                self.by_session.pop(run.session_id, None)
        run.status = "done"
        run.emit("title", title=title)
        run.emit("run_done", content=run.assistant_text, usage=usage, elapsed=elapsed)

    def _worker(self):
        while True:
            rid = self.queue.get()
            with self.lock:
                run = self.runs.get(rid)
                if run is None or run.finished:
                    continue
                if run.stop_requested:
                    run.status = "stopped"
                    self.by_session.pop(run.session_id, None)
                    run.emit("run_error", message="stopped")
                    run.finish()
                    continue
                self.current = run
            try:
                self._execute(run)
            except Exception as e:
                run.emit("run_error", message=f"{type(e).__name__}: {e}")
            finally:
                A._TOOL_GUARD = None
                A._APPROVAL_HOOK = None
                A.STOP_FLAG.clear()
                with self.lock:
                    if self.current is run:
                        self.current = None
                    if self.by_session.get(run.session_id) is run:
                        self.by_session.pop(run.session_id, None)
                run.finish()


class WebApp:
    def __init__(self, home=None, token=None, local_only=True, html_path=None):
        self.home = os.path.abspath(home or os.environ.get("AGENT_WEB_HOME")
                                    or os.path.join(A.USER_HOME, "web"))
        self.store = Store(self.home)
        self.token = str(token or os.environ.get("AGENT_WEB_TOKEN") or secrets.token_urlsafe(24)).strip()
        if not (8 <= len(self.token) <= 128) or not re.fullmatch(r"[A-Za-z0-9_.~-]+", self.token):
            raise ValueError("访问令牌至少 8 位，只能包含字母、数字与 _ . ~ -")
        self.local_only = bool(local_only)
        self.html_path = html_path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "web_ui.html")
        self.manager = RunManager(self)
        A.API_KEY = self.current_api_key() or A.API_KEY

    def current_api_key(self):
        env_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
        if env_key:
            return env_key
        try:
            with open(A.KEY_FILE, encoding="utf-8") as f:
                return f.read().strip()
        except Exception:
            return ""

    def api_key_source(self):
        if os.environ.get("DEEPSEEK_API_KEY", "").strip():
            return "env"
        try:
            with open(A.KEY_FILE, encoding="utf-8") as f:
                if f.read().strip():
                    return "key.txt"
        except Exception:
            pass
        return "none"

    def settings_public(self):
        settings = self.store.get_settings()
        settings["has_api_key"] = bool(self.current_api_key())
        settings["api_key_source"] = self.api_key_source()
        settings["permissions"] = [{"id": p, "label": PERMISSION_LABELS[p]} for p in PERMISSIONS]
        settings["models"] = MODEL_SUGGESTIONS + ([self.store.get_settings().get("default_model")]
                                                 if self.store.get_settings().get("default_model") not in MODEL_SUGGESTIONS else [])
        return settings

    def recent_workspaces(self):
        out = []
        for s in self.store.list_sessions():
            ws = s["workspace"]
            if os.path.isdir(ws) and ws not in out:
                out.append(ws)
        default = self.store.get_settings().get("default_workspace")
        if default and os.path.isdir(default) and default not in out:
            out.append(default)
        return out[:12]

    def bootstrap(self):
        settings = self.settings_public()
        sessions = self.store.list_sessions()
        for s in sessions:
            s["active_run"] = self.manager.active_for(s["id"])
        return {"name": "DeepSeek Agent", "version": A.AGENT_VERSION,
                "sessions": sessions, "settings": settings,
                "workspaces": self.recent_workspaces(),
                "platform": A.PLAT, "default_workspace": A.BASE}

    def validate_session_patch(self, data, existing, active):
        updates = {}
        if "title" in data:
            title = str(data.get("title") or "").strip()[:120]
            updates["title"] = title or "新会话"
        if "model" in data:
            if active:
                raise ValueError("运行中的会话不能切换模型")
            model = str(data.get("model") or "").strip()
            if not model or len(model) > 100:
                raise ValueError("模型名无效")
            updates["model"] = model
        if "permission" in data:
            if active:
                raise ValueError("运行中的会话不能切换权限")
            permission = str(data.get("permission") or "")
            if permission not in PERMISSIONS:
                raise ValueError("未知权限模式")
            updates["permission"] = permission
        if "workspace" in data:
            if active:
                raise ValueError("运行中的会话不能切换工作目录")
            workspace = os.path.abspath(os.path.expanduser(str(data.get("workspace") or "").strip()))
            if not os.path.isdir(workspace):
                raise ValueError("工作目录不存在")
            updates["workspace"] = workspace
        for key in ("pinned", "archived"):
            if key in data:
                updates[key] = bool(data[key])
        return updates

    def validate_settings(self, data):
        updates = {}
        if "default_model" in data:
            model = str(data.get("default_model") or "").strip()
            if not model or len(model) > 100:
                raise ValueError("默认模型名无效")
            updates["default_model"] = model
        if "default_permission" in data:
            p = str(data.get("default_permission") or "")
            if p not in PERMISSIONS:
                raise ValueError("未知默认权限")
            updates["default_permission"] = p
        if "default_workspace" in data:
            ws = os.path.abspath(os.path.expanduser(str(data.get("default_workspace") or "").strip()))
            if not os.path.isdir(ws):
                raise ValueError("默认工作目录不存在")
            updates["default_workspace"] = ws
        for key, lo, hi, cast in (("max_rounds", 1, 100, int), ("max_tokens", 256, 32768, int),
                                  ("shell_timeout", 1, 3600, int), ("temperature", 0.0, 2.0, float)):
            if key in data:
                try:
                    value = cast(data[key])
                except (TypeError, ValueError):
                    raise ValueError(f"{key} 不是有效数字")
                if value < lo or value > hi:
                    raise ValueError(f"{key} 超出范围 {lo}–{hi}")
                updates[key] = value
        return updates

    def _api_key_write(self, value):
        value = str(value or "").strip()
        if not value:
            return
        if len(value) > 300 or any(ch.isspace() for ch in value):
            raise ValueError("API Key 格式无效")
        A._write_secret_file(A.KEY_FILE, value)
        A.API_KEY = value


class WebHandler(BaseHTTPRequestHandler):
    server_version = "DeepSeekAgentWeb/" + A.AGENT_VERSION
    protocol_version = "HTTP/1.1"

    @property
    def app(self):
        return self.server.app

    def log_message(self, fmt, *args):
        if getattr(self.server, "access_log", False):
            sys.stderr.write("[web] " + (fmt % args) + "\n")

    def _query(self):
        return parse_qs(urlsplit(self.path).query)

    def _route(self):
        return urlsplit(self.path).path.rstrip("/") or "/"

    def _has_token(self, query=None):
        query = query if query is not None else self._query()
        supplied = self.headers.get("X-Agent-Token") or (query.get("token") or [""])[0]
        try:
            return hmac.compare_digest(str(supplied), str(self.app.token))
        except Exception:
            return False

    def _security_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")

    def _json(self, obj, status=200):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self._security_headers()
        self.end_headers()
        self.wfile.write(raw)

    def _text(self, text, status=200, content_type="text/plain; charset=utf-8", extra=None):
        raw = text.encode("utf-8") if isinstance(text, str) else text
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self._security_headers()
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _empty(self, status=204):
        self.send_response(status)
        self._security_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _error_json(self, status, message):
        self._json({"error": message}, status=status)

    def _body_json(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ValueError("Content-Length 无效")
        if length < 0 or length > MAX_BODY_BYTES:
            raise ValueError("请求体过大")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            raise ValueError("请求体不是有效 JSON")
        if not isinstance(data, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return data

    def _serve_ui(self, query):
        if not self.app.local_only and not self._has_token(query):
            self._text("<!doctype html><meta charset='utf-8'><title>DeepSeek Agent</title>"
                       "<body style='font-family:system-ui;padding:40px'><h2>需要访问令牌</h2>"
                       "<p>请使用启动时终端打印的带 <code>?token=…</code> 的完整地址。</p>",
                       401, "text/html; charset=utf-8")
            return
        try:
            with open(self.app.html_path, encoding="utf-8") as f:
                html = f.read()
        except Exception as e:
            self._text(f"web_ui.html 读取失败: {e}", 500)
            return
        html = html.replace("__AGENT_TOKEN_JSON__", json.dumps(self.app.token))
        html = html.replace("__AGENT_VERSION__", A.AGENT_VERSION)
        csp = ("default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
               "script-src 'self' 'unsafe-inline'; connect-src 'self'; base-uri 'none'; "
               "frame-ancestors 'none'")
        self._text(html, 200, "text/html; charset=utf-8",
                   {"Content-Security-Policy": csp, "Cache-Control": "no-store"})

    def _session_or_404(self, sid):
        sess = self.app.store.get_session(sid)
        if sess is None:
            self._error_json(404, "会话不存在")
        return sess

    def _safe_workspace_path(self, workspace, rel):
        rel = str(rel or "").replace("\\", "/").strip()
        if rel.startswith("/") or rel.startswith("~") or "\x00" in rel:
            raise ValueError("非法路径")
        base = os.path.realpath(workspace)
        full = os.path.realpath(os.path.join(base, rel))
        if os.path.commonpath([os.path.normcase(base), os.path.normcase(full)]) != os.path.normcase(base):
            raise ValueError("路径超出工作目录")
        return full, rel.strip("/")

    # ---------- GET ----------
    def do_GET(self):
        query = self._query()
        route = self._route()
        if route in ("/", "/index.html"):
            return self._serve_ui(query)
        if route == "/favicon.ico":
            return self._empty()
        if route == "/api/health":
            return self._json({"ok": True, "name": "DeepSeek Agent", "version": A.AGENT_VERSION})
        if not route.startswith("/api/"):
            return self._error_json(404, "not found")
        if not self._has_token(query):
            return self._error_json(401, "未授权：请刷新页面或使用正确的访问令牌")
        try:
            return self._api_get(route, query)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except ValueError as e:
            return self._error_json(400, str(e))
        except Exception as e:
            return self._error_json(500, f"{type(e).__name__}: {e}")

    def _api_get(self, route, query):
        app = self.app
        if route == "/api/bootstrap":
            return self._json(app.bootstrap())
        if route == "/api/sessions":
            sessions = app.store.list_sessions()
            for sess in sessions:
                sess["active_run"] = app.manager.active_for(sess["id"])
            return self._json({"sessions": sessions})
        if route.startswith("/api/sessions/"):
            sid = route.split("/")[3]
            sess = self._session_or_404(sid)
            if sess is None:
                return
            sess["active_run"] = app.manager.active_for(sid)
            return self._json({"session": sess})
        if route == "/api/settings":
            return self._json({"settings": app.settings_public()})
        if route.startswith("/api/runs/") and route.endswith("/events"):
            rid = route.split("/")[3]
            run = app.manager.get(rid)
            if run is None:
                return self._error_json(404, "任务不存在或已过期")
            return self._stream_run(run, query)
        if route == "/api/jobs":
            return self._json({"jobs": self._jobs_public()})
        if route.startswith("/api/jobs/"):
            jid = route.split("/")[3]
            job = A._find_job(jid)
            if job is None:
                return self._error_json(404, "任务不存在")
            tail = int((query.get("tail") or ["4000"])[0])
            wait = int((query.get("wait") or ["0"])[0])
            res = A._job_output(job.id, wait=wait, tail=tail)
            return self._json({"job": self._job_public(job), "ok": bool(res.ok), "output": str(res)})
        if route == "/api/files":
            sid = (query.get("session_id") or [""])[0]
            sess = self._session_or_404(sid)
            if sess is None:
                return
            rel = (query.get("path") or [""])[0]
            full, rel = self._safe_workspace_path(sess["workspace"], rel)
            if not os.path.isdir(full):
                return self._error_json(400, "不是目录")
            skip = {".git", ".agent", ".agent_user", "__pycache__", "node_modules", ".venv", "venv"}
            items = []
            for entry in sorted(os.scandir(full), key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower())):
                if entry.name in skip or A._deny_secret(os.path.join(full, entry.name)):
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                items.append({"name": entry.name,
                              "path": (rel + "/" + entry.name).strip("/"),
                              "is_dir": entry.is_dir(follow_symlinks=False),
                              "size": st.st_size, "mtime": st.st_mtime})
                if len(items) >= 1000:
                    break
            return self._json({"workspace": sess["workspace"], "path": rel, "items": items})
        if route == "/api/file":
            sid = (query.get("session_id") or [""])[0]
            sess = self._session_or_404(sid)
            if sess is None:
                return
            rel = (query.get("path") or [""])[0]
            full, rel = self._safe_workspace_path(sess["workspace"], rel)
            return self._file_preview(full, rel)
        return self._error_json(404, "not found")

    def _file_preview(self, full, rel):
        if not os.path.isfile(full):
            return self._error_json(404, "文件不存在")
        if A._deny_secret(full):
            return self._error_json(403, "凭据文件不可预览")
        try:
            size = os.path.getsize(full)
        except OSError:
            return self._error_json(404, "文件不存在")
        if size > MAX_PREVIEW_BYTES:
            return self._error_json(413, "文件过大，无法预览")
        ext = os.path.splitext(full)[1].lower().lstrip(".")
        if ext in IMAGE_MIMES:
            with open(full, "rb") as f:
                data = f.read()
            return self._json({"path": rel, "name": os.path.basename(full), "size": size,
                               "binary": True, "mime": IMAGE_MIMES[ext],
                               "data_url": f"data:{IMAGE_MIMES[ext]};base64," + base64.b64encode(data).decode("ascii")})
        with open(full, "rb") as f:
            raw = f.read()
        if b"\x00" in raw[:8192] and ext not in ("md", "txt", "json"):
            return self._json({"path": rel, "name": os.path.basename(full), "size": size,
                               "binary": True, "mime": mimetypes.guess_type(full)[0] or "application/octet-stream"})
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("utf-8", errors="replace")
        truncated = len(text) > MAX_PREVIEW_CHARS
        if truncated:
            text = text[:MAX_PREVIEW_CHARS]
        return self._json({"path": rel, "name": os.path.basename(full), "size": size,
                           "binary": False, "content": text, "truncated": truncated,
                           "ext": ext, "mime": mimetypes.guess_type(full)[0] or "text/plain"})

    def _job_public(self, job):
        rc = job.status()
        return {"id": job.id, "running": rc is None, "returncode": rc,
                "cmd": job.cmd, "cwd": job.cwd, "pid": job.proc.pid,
                "started": job.started, "elapsed": (job.ended or _now()) - job.started}

    def _jobs_public(self):
        with A.JOBS_LOCK:
            jobs = list(A._JOBS.values())
        return [self._job_public(job) for job in jobs]

    def _stream_run(self, run, query):
        try:
            after = int((query.get("after") or [self.headers.get("Last-Event-ID") or "0"])[0])
        except (TypeError, ValueError):
            after = 0
        after = max(0, after)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self._security_headers()
        self.end_headers()
        self.close_connection = True
        try:
            while True:
                events, finished = run.wait_events(after, timeout=15.0)
                for ev in events:
                    after = max(after, int(ev.get("seq", after)))
                    payload = json.dumps(ev, ensure_ascii=False)
                    self.wfile.write(
                        f"id: {ev.get('seq', '')}\nevent: message\ndata: {payload}\n\n".encode("utf-8"))
                if events:
                    self.wfile.flush()
                else:
                    self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
                if finished and after >= len(run.events):
                    break
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    # ---------- mutations ----------
    def do_POST(self):
        return self._mutate("POST")

    def do_PATCH(self):
        return self._mutate("PATCH")

    def do_DELETE(self):
        return self._mutate("DELETE")

    def _mutate(self, method):
        route = self._route()
        if not self._has_token():
            return self._error_json(401, "未授权")
        try:
            if method in ("POST", "PATCH"):
                ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if ctype != "application/json":
                    return self._error_json(415, "Content-Type 必须是 application/json")
                data = self._body_json()
            else:
                data = {}
            return self._api_mutate(method, route, data)
        except ValueError as e:
            return self._error_json(400, str(e))
        except sqlite3.IntegrityError as e:
            return self._error_json(409, f"数据库约束冲突: {e}")
        except Exception as e:
            return self._error_json(500, f"{type(e).__name__}: {e}")

    def _api_mutate(self, method, route, data):
        app = self.app
        parts = route.strip("/").split("/")
        if method == "POST" and route == "/api/sessions":
            settings = app.store.get_settings()
            workspace = os.path.abspath(os.path.expanduser(
                str(data.get("workspace") or settings["default_workspace"]).strip()))
            if not os.path.isdir(workspace):
                raise ValueError("工作目录不存在")
            model = str(data.get("model") or settings["default_model"]).strip()
            if not model or len(model) > 100:
                raise ValueError("模型名无效")
            permission = str(data.get("permission") or settings["default_permission"])
            if permission not in PERMISSIONS:
                raise ValueError("未知权限模式")
            title = str(data.get("title") or "新会话").strip()[:120] or "新会话"
            sess = app.store.create_session(title, workspace, model, permission)
            return self._json({"session": sess}, 201)
        if method == "POST" and len(parts) == 4 and parts[1] == "sessions" and parts[3] == "message":
            sid = parts[2]
            sess = self._session_or_404(sid)
            if sess is None:
                return
            text = str(data.get("text") or "").strip()
            if not text:
                raise ValueError("消息不能为空")
            if len(text) > 200000:
                raise ValueError("消息过长")
            run, conflict = app.manager.start(sid, text)
            if run is None:
                if conflict == "missing":
                    return self._error_json(404, "会话不存在")
                return self._json({"error": "该会话已有任务在运行或排队", "active_run": conflict.public()}, 409)
            return self._json({"run_id": run.id, "status": "queued"}, 202)
        if method == "POST" and len(parts) == 4 and parts[1] == "runs" and parts[3] == "stop":
            ok = app.manager.stop(parts[2])
            return self._json({"ok": ok})
        if method == "POST" and len(parts) == 3 and parts[1] == "approvals":
            ok = app.manager.resolve_approval(parts[2], str(data.get("decision") or ""))
            if not ok:
                return self._error_json(404, "审批已处理或不存在")
            return self._json({"ok": True})
        if method == "POST" and route == "/api/settings":
            updates = app.validate_settings(data)
            if "api_key" in data:
                app._api_key_write(data.get("api_key"))
            if updates:
                app.store.set_settings(updates)
            return self._json({"settings": app.settings_public()})
        if method == "PATCH" and len(parts) == 3 and parts[1] == "sessions":
            sid = parts[2]
            sess = self._session_or_404(sid)
            if sess is None:
                return
            updates = app.validate_session_patch(data, sess, app.manager.active_for(sid) is not None)
            if updates:
                sess = app.store.update_session(sid, **updates)
            return self._json({"session": sess})
        if method == "DELETE" and len(parts) == 3 and parts[1] == "sessions":
            sid = parts[2]
            if app.manager.active_for(sid):
                return self._error_json(409, "运行中的会话不能删除，请先停止任务")
            if not app.store.delete_session(sid):
                return self._error_json(404, "会话不存在")
            return self._json({"ok": True})
        if method == "POST" and len(parts) == 4 and parts[1] == "jobs" and parts[3] == "kill":
            job = A._find_job(parts[2])
            if job is None:
                return self._error_json(404, "任务不存在")
            return self._json({"ok": True, "result": A._job_kill(job.id)})
        return self._error_json(404, "not found")


class WebHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, app, access_log=False):
        self.app = app
        self.access_log = access_log
        super().__init__(addr, WebHandler)


def build_server(app, host="127.0.0.1", port=8765):
    return WebHTTPServer((host, int(port)), app, access_log=os.environ.get("AGENT_WEB_LOG") == "1")


def _is_loopback(host):
    return str(host).strip().lower() in ("127.0.0.1", "localhost", "::1")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="agent.py", description="DeepSeek Agent 本地 Web 工作台")
    parser.add_argument("port_pos", nargs="?", type=int, help="监听端口（默认 8765）")
    parser.add_argument("--host", default=os.environ.get("AGENT_WEB_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--home", default=None, help="Web 数据库目录（默认程序目录 .agent_user/web）")
    parser.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    parser.add_argument("--token", default=None, help="固定访问令牌（默认随机生成）")
    parser.add_argument("--access-log", action="store_true", help="在终端打印 HTTP 访问日志")
    args = parser.parse_args(argv)
    port = args.port if args.port is not None else (args.port_pos if args.port_pos is not None
                                                    else int(os.environ.get("AGENT_WEB_PORT", "8765")))
    local_only = _is_loopback(args.host)
    try:
        app = WebApp(home=args.home, token=args.token, local_only=local_only)
    except ValueError as e:
        print(f"Web 配置无效：{e}", file=sys.stderr)
        return 1
    try:
        server = build_server(app, args.host, port)
    except OSError as e:
        print(f"无法启动 Web 服务：{e}", file=sys.stderr)
        return 1
    server.access_log = bool(args.access_log)
    actual_port = server.server_address[1]
    host_for_url = "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host
    url = f"http://{host_for_url}:{actual_port}/"
    if not local_only:
        url += "?token=" + app.token
    print()
    print(A._c(f"DeepSeek Agent Web {A.AGENT_VERSION}", "w_brand", "bold"))
    print(f"地址: {url}")
    if local_only:
        print("访问令牌已自动注入本机页面；服务仅监听本机。按 Ctrl+C 停止。")
    else:
        print("服务监听非回环地址：请只通过上面带令牌的完整地址访问，按 Ctrl+C 停止。")
    print()
    sys.stdout.flush()
    if not args.no_open and os.environ.get("AGENT_WEB_NO_OPEN") != "1":
        try:
            threading.Timer(0.6, lambda: webbrowser.open(url)).start()
        except Exception:
            pass
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print()
        return 130
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
