#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Web 工作台离线自检：真实 HTTP/SSE + 脚本化模型，不访问外网。"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

import agent as A
import web as W
from test_agent import FakeAPI, _final_response, _tool_response, _write_text, isolated


class WebHarness:
    def __init__(self, root):
        self.workspace = os.path.join(root, "workspace")
        os.makedirs(self.workspace, exist_ok=True)
        self.web_home = os.path.join(root, "web_home")
        html_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web_ui.html")
        self.app = W.WebApp(home=self.web_home, token="test-token", local_only=True, html_path=html_path)
        self.server = W.WebHTTPServer(("127.0.0.1", 0), self.app)
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        A._shutdown_jobs()
        with A.JOBS_LOCK:
            A._JOBS.clear()

    def raw(self, method, path, payload=None, token="test-token", headers=None):
        h = dict(headers or {})
        if token is not None:
            h["X-Agent-Token"] = token
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            h["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def call(self, method, path, payload=None, token="test-token"):
        status, body = self.raw(method, path, payload, token)
        try:
            data = json.loads(body.decode("utf-8"))
        except Exception:
            data = {"raw": body}
        return status, data

    def create(self, **kw):
        payload = {"workspace": self.workspace, "model": "test-model",
                   "permission": "workspace-write", "title": "新会话"}
        payload.update(kw)
        status, data = self.call("POST", "/api/sessions", payload)
        if status != 201:
            raise AssertionError(f"create session failed: {status} {data}")
        return data["session"]

    def upload(self, sid, name, data, token="test-token", extra=""):
        """POST /api/upload：原始字节流。（返回 status, dict）"""
        url = (f"{self.base}/api/upload?session_id={urllib.parse.quote(sid)}"
               f"&name={urllib.parse.quote(name)}{extra}")
        headers = {"X-Agent-Token": token, "Content-Type": "application/octet-stream"}
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def send(self, sid, text):
        status, data = self.call("POST", f"/api/sessions/{sid}/message", {"text": text})
        if status != 202:
            raise AssertionError(f"send failed: {status} {data}")
        return data["run_id"]

    def read_events(self, run_id, on_event=None, timeout=20):
        url = f"{self.base}/api/runs/{run_id}/events?after=0&token=test-token"
        events = []
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            while True:
                raw = resp.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if not line.startswith("data:"):
                    continue
                ev = json.loads(line[5:].strip())
                events.append(ev)
                if on_event is not None:
                    on_event(ev)
        return events


class WebTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="agent_web_test_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self._isolated = isolated(self.tmp)
        self._isolated.__enter__()
        self.addCleanup(self._isolated.__exit__, None, None, None)
        self.harness = WebHarness(self.tmp)
        self.addCleanup(self.harness.close)
        self.ws = self.harness.workspace

    def events_of(self, events, etype):
        return [e for e in events if e.get("type") == etype]


class WebMemoryTest(WebTestBase):
    def test_memory_export_endpoint(self):
        A._mem_set("project", "api", "web 记忆")
        A._summary_write("project", "web 摘要")
        A._mem_set("user", "pref", "英文短句")
        status, data = self.harness.call("GET", "/api/memory")
        self.assertEqual(status, 200)
        self.assertEqual(data["scopes"]["project"]["entries"][0]["key"], "api")
        self.assertEqual(data["scopes"]["user"]["summary_file"].endswith("summary.md"), True)
        self.assertIn("web", data["scopes"]["project"]["summary"])
        status, _ = self.harness.raw("GET", "/api/memory", token=None)
        self.assertEqual(status, 401)

    def test_memory_import_endpoint(self):
        A._mem_set("project", "keep", "原值")
        A._mem_set("user", "pref", "英文短句")
        md = A.memory_export_text("all", "md")
        A._mem_del("project", "keep")
        A._mem_del("user", "pref")
        status, data = self.harness.call("POST", "/api/memory/import",
                                         {"text": md, "scope": "all", "mode": "merge"})
        self.assertEqual(status, 200)
        self.assertEqual(data["result"]["project"]["added"], 1)
        self.assertEqual(data["result"]["user"]["added"], 1)
        self.assertEqual(A._mem_get("project", "keep")["value"], "原值")
        self.assertEqual(data["memory"]["scopes"]["user"]["entries"][0]["key"], "pref")
        status, data = self.harness.call("POST", "/api/memory/import",
                                         {"text": "## User Memory\n\n### entries (1)\n\n#### #1 solo\n\nv\n",
                                          "scope": "user", "mode": "replace"})
        self.assertEqual(status, 200)
        self.assertEqual([e["key"] for e in data["memory"]["scopes"]["user"]["entries"]], ["solo"])
        self.assertEqual(A._mem_get("project", "keep")["value"], "原值")
        status, _ = self.harness.call("POST", "/api/memory/import", {"text": "没用的文本"})
        self.assertEqual(status, 400)
        status, _ = self.harness.call("POST", "/api/memory/import", {"text": md, "mode": "bad"})
        self.assertEqual(status, 400)


class WebCoreTest(WebTestBase):
    def test_auth_bootstrap_ui_and_static_contract(self):
        status, _ = self.harness.raw("GET", "/api/bootstrap", token=None)
        self.assertEqual(status, 401)
        status, _ = self.harness.raw("GET", "/api/bootstrap", token="wrong")
        self.assertEqual(status, 401)
        status, data = self.harness.call("GET", "/api/bootstrap")
        self.assertEqual(status, 200)
        self.assertEqual(data["name"], "DeepSeek Agent")
        self.assertIn("workspace-write", [p["id"] for p in data["settings"]["permissions"]])
        status, raw = self.harness.raw("GET", "/", token=None)
        self.assertEqual(status, 200)
        html = raw.decode("utf-8")
        self.assertIn('const TOKEN = "test-token"', html)
        self.assertNotIn("__AGENT_TOKEN_JSON__", html)
        self.assertNotIn("__AGENT_VERSION__", html)
        # Web 首屏与终端欢迎页使用同一份文案，改动时两边必须同步
        self.assertIn(A.AGENT_TAGLINE, html)
        for feature in A.WELCOME_FEATURES:
            self.assertIn(feature, html)
        for label, prompt in A.WELCOME_SUGGESTIONS:
            self.assertIn(label, html)
            self.assertIn(prompt, html)
        status, health = self.harness.call("GET", "/api/health", token=None)
        self.assertEqual(status, 200)
        self.assertTrue(health["ok"])

    def test_page_script_parses(self):
        # 页面脚本里一个漏掉的逗号会让整段 JS 解析失败, 界面直接空掉,
        # 服务器和 HTML 却都返回 200 —— 有 node 就做一次真语法校验
        node = shutil.which("node")
        if not node:
            self.skipTest("未安装 node, 跳过 JS 语法校验")
        status, raw = self.harness.raw("GET", "/", token=None)
        self.assertEqual(status, 200)
        html = raw.decode("utf-8")
        scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
        self.assertTrue(scripts)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "page.js")
            _write_text(path, "\n".join(scripts))
            proc = subprocess.run([node, "--check", path], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])

    def test_chat_streams_tools_persists_and_lists(self):
        _write_text(os.path.join(self.ws, "hello.txt"), "hello web\n")
        api = FakeAPI([
            [_tool_response("r1", "read", {"path": "hello.txt"})],
            [{"_token": "我读到了 hello web"}, _final_response("我读到了 hello web")],
        ])
        old = A.call_api_stream
        A.call_api_stream = api
        self.addCleanup(setattr, A, "call_api_stream", old)
        sess = self.harness.create()
        rid = self.harness.send(sess["id"], "读取 hello.txt 并总结")
        events = self.harness.read_events(rid)
        types = [e["type"] for e in events]
        self.assertIn("tool_start", types)
        self.assertIn("tool_done", types)
        self.assertIn("run_done", types)
        tool_done = self.events_of(events, "tool_done")[0]
        self.assertEqual(tool_done["name"], "read")
        self.assertTrue(tool_done["ok"])
        self.assertIn("hello web", tool_done["result"])
        self.assertEqual("".join(e["text"] for e in self.events_of(events, "token")), "我读到了 hello web")
        done = self.events_of(events, "run_done")[0]
        self.assertEqual(done["content"], "我读到了 hello web")
        self.assertEqual(done["usage"]["calls"], 0)
        status, detail = self.harness.call("GET", f"/api/sessions/{sess['id']}")
        self.assertEqual(status, 200)
        s = detail["session"]
        self.assertEqual(s["title"], "读取 hello.txt 并总结")
        self.assertEqual([m["role"] for m in s["messages"]], ["user", "assistant", "tool", "assistant"])
        self.assertEqual(s["messages"][2]["content"].strip(), "hello web")
        self.assertIsNone(s["active_run"])
        status, listing = self.harness.call("GET", "/api/sessions")
        self.assertEqual(status, 200)
        item = next(x for x in listing["sessions"] if x["id"] == sess["id"])
        self.assertEqual(item["title"], "读取 hello.txt 并总结")
        self.assertEqual(item["message_count"], 4)

    def test_read_only_blocks_write_tool(self):
        api = FakeAPI([
            [_tool_response("w1", "write", {"path": "blocked.txt", "content": "no"})],
            [_final_response("只读模式无法写入")],
        ])
        old = A.call_api_stream
        A.call_api_stream = api
        self.addCleanup(setattr, A, "call_api_stream", old)
        sess = self.harness.create(permission="read-only")
        rid = self.harness.send(sess["id"], "尝试写入文件")
        events = self.harness.read_events(rid)
        td = self.events_of(events, "tool_done")[0]
        self.assertFalse(td["ok"])
        self.assertIn("read-only mode", td["result"])
        self.assertFalse(os.path.exists(os.path.join(self.ws, "blocked.txt")))
        self.assertTrue(self.events_of(events, "run_done"))

    def test_approval_deny_prevents_dangerous_shell(self):
        victim = os.path.join(self.ws, "victim")
        os.makedirs(victim)
        _write_text(os.path.join(victim, "keep.txt"), "keep\n")
        api = FakeAPI([
            [_tool_response("s1", "shell", {"cmd": "Remove-Item -Recurse -Force ./victim",
                                            "purpose": "测试危险命令"})],
            [_final_response("已取消危险操作")],
        ])
        old = A.call_api_stream
        A.call_api_stream = api
        self.addCleanup(setattr, A, "call_api_stream", old)
        sess = self.harness.create()
        seen = []

        def on_event(ev):
            if ev.get("type") == "approval":
                seen.append(ev)
                self.assertEqual(ev["kind"], "dangerous_shell")
                status, res = self.harness.call("POST", f"/api/approvals/{ev['approval_id']}", {"decision": "deny"})
                self.assertEqual(status, 200, res)

        rid = self.harness.send(sess["id"], "执行危险删除")
        events = self.harness.read_events(rid, on_event=on_event)
        self.assertEqual(len(seen), 1)
        resolved = self.events_of(events, "approval_resolved")[0]
        self.assertEqual(resolved["decision"], "deny")
        td = self.events_of(events, "tool_done")[0]
        self.assertFalse(td["ok"])
        self.assertIn("denied", td["result"])
        self.assertTrue(os.path.isfile(os.path.join(victim, "keep.txt")))
        self.assertTrue(self.events_of(events, "run_done"))

    def test_file_api_and_secret_path_traversal_protection(self):
        _write_text(os.path.join(self.ws, "hello.txt"), "hello file\n")
        _write_text(os.path.join(self.ws, "sub", "a.md"), "# A\n\nbody\n")
        _write_text(os.path.join(self.ws, ".env"), "TOKEN=not-visible\n")
        _write_text(os.path.join(self.tmp, "outside.txt"), "outside\n")
        sess = self.harness.create()
        q = f"session_id={sess['id']}"
        status, listing = self.harness.call("GET", f"/api/files?{q}")
        self.assertEqual(status, 200)
        names = [i["name"] for i in listing["items"]]
        self.assertIn("hello.txt", names)
        self.assertIn("sub", names)
        self.assertNotIn(".env", names)  # 凭据文件不出现在目录列表里
        status, sub = self.harness.call("GET", f"/api/files?{q}&path=sub")
        self.assertEqual(status, 200)
        self.assertEqual([i["name"] for i in sub["items"]], ["a.md"])
        status, preview = self.harness.call("GET", f"/api/file?{q}&path=hello.txt")
        self.assertEqual(status, 200)
        self.assertEqual(preview["content"], "hello file\n")
        status, _ = self.harness.call("GET", f"/api/file?{q}&path=.env")
        self.assertEqual(status, 403)
        status, _ = self.harness.call("GET", f"/api/file?{q}&path=../outside.txt")
        self.assertEqual(status, 400)
        status, _ = self.harness.call("GET", f"/api/file?{q}&path=sub/../../outside.txt")
        self.assertEqual(status, 400)

    def test_upload_writes_file_dedupes_and_rejects_bad(self):
        sid = self.harness.create()["id"]
        status, data = self.harness.upload(sid, "报告.txt", "hello 上传\n".encode("utf-8"))
        self.assertEqual(status, 201)
        self.assertEqual(data["path"], "uploads/报告.txt")
        self.assertEqual(data["size"], len("hello 上传\n".encode("utf-8")))
        target = os.path.join(self.ws, "uploads", "报告.txt")
        self.assertTrue(os.path.isfile(target))
        # 同名不覆盖，自动加 -1
        status, data2 = self.harness.upload(sid, "报告.txt", b"second")
        self.assertEqual(status, 201)
        self.assertEqual(data2["path"], "uploads/报告-1.txt")
        with open(target, encoding="utf-8") as f:
            self.assertEqual(f.read(), "hello 上传\n")
        # 上传后能被现有预览接口读到
        status, preview = self.harness.call("GET", f"/api/file?session_id={sid}&path=" + urllib.parse.quote("uploads/报告.txt"))
        self.assertEqual(status, 200)
        self.assertIn("hello 上传", preview["content"])
        # 空文件 / 凭据文件名 / 越界目录 / 无 token 全部拒绝
        status, _ = self.harness.upload(sid, "empty.txt", b"")
        self.assertEqual(status, 400)
        status, _ = self.harness.upload(sid, "key.txt", b"secret")
        self.assertEqual(status, 400)
        self.assertFalse(os.path.exists(os.path.join(self.ws, "uploads", "key.txt")))
        status, _ = self.harness.upload(sid, "a.txt", b"x", token="wrong")
        self.assertEqual(status, 401)
        status, _ = self.harness.upload(sid, "escape.txt", b"x", extra="&dir=../outside")
        self.assertEqual(status, 400)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "outside", "escape.txt")))
        # 未知会话
        status, _ = self.harness.upload("no-such-session", "x.txt", b"x")
        self.assertEqual(status, 404)

    def test_settings_and_session_crud(self):
        status, res = self.harness.call("POST", "/api/settings", {
            "default_model": "settings-model", "default_permission": "read-only",
            "default_workspace": self.ws, "max_rounds": 9,
            "temperature": 0.3, "shell_timeout": 45})
        self.assertEqual(status, 200, res)
        settings = res["settings"]
        self.assertEqual(settings["default_model"], "settings-model")
        self.assertEqual(settings["max_rounds"], 9)
        status, err = self.harness.call("POST", "/api/settings", {"temperature": 9})
        self.assertEqual(status, 400)
        self.assertIn("temperature", err["error"])
        sess = self.harness.create(model="settings-model", permission="read-only")
        sid = sess["id"]
        status, res = self.harness.call("PATCH", f"/api/sessions/{sid}", {
            "title": "重命名", "model": "other-model", "permission": "full-access"})
        self.assertEqual(status, 200, res)
        self.assertEqual(res["session"]["title"], "重命名")
        self.assertEqual(res["session"]["model"], "other-model")
        self.assertEqual(res["session"]["permission"], "full-access")
        status, res = self.harness.call("POST", "/api/sessions", {"title": "默认设置会话"})
        self.assertEqual(status, 201)
        self.assertEqual(res["session"]["model"], "settings-model")
        self.assertEqual(res["session"]["permission"], "read-only")
        status, _ = self.harness.call("DELETE", f"/api/sessions/{sid}")
        self.assertEqual(status, 200)
        status, _ = self.harness.call("GET", f"/api/sessions/{sid}")
        self.assertEqual(status, 404)
        status, _ = self.harness.call("POST", "/api/sessions", {"workspace": os.path.join(self.tmp, "missing")})
        self.assertEqual(status, 400)

    def test_bad_requests_and_content_type(self):
        status, raw = self.harness.raw("POST", "/api/sessions", payload=None)
        self.assertEqual(status, 415)  # 没有 application/json
        req = urllib.request.Request(self.harness.base + "/api/sessions", data=b"not json",
                                     headers={"X-Agent-Token": "test-token", "Content-Type": "application/json"},
                                     method="POST")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(cm.exception.code, 400)
        status, _ = self.harness.call("GET", "/api/not-found")
        self.assertEqual(status, 404)


    def test_stop_interrupts_running_shell(self):
        """停止键必须真的打断正在跑的长命令, 不能等 SHELL_TIMEOUT 才停。"""
        api = FakeAPI([
            [_tool_response("r1", "shell", {"cmd": "sleep 30", "purpose": "long wait"})],
            [_final_response("不该跑到这里")],
        ])
        old = A.call_api_stream
        A.call_api_stream = api
        self.addCleanup(setattr, A, "call_api_stream", old)
        sess = self.harness.create()
        rid = self.harness.send(sess["id"], "跑个长命令")
        holder = {}

        def on_event(ev):
            if ev.get("type") == "tool_start" and not holder.get("sent"):
                holder["sent"] = True
                holder["t0"] = time.time()
                holder["status"], holder["body"] = self.harness.call("POST", f"/api/runs/{rid}/stop", {})

        events = self.harness.read_events(rid, on_event=on_event, timeout=15)
        self.assertTrue(holder.get("sent"), "tool_start 没等到")
        self.assertEqual(holder["status"], 200)
        self.assertLess(time.time() - holder["t0"], 5.0, "停止响应过慢")
        self.assertTrue(self.events_of(events, "run_error"), "缺 run_error")
        self.assertEqual(self.events_of(events, "run_error")[0]["message"], "stopped")
        self.assertFalse(self.events_of(events, "run_done"), "停止后不应再有 run_done")
        self.assertEqual(len(api.calls), 1, "停止后不该再请求模型")


class WebParallelTest(WebTestBase):
    def test_different_workspaces_run_in_parallel(self):
        """不同工作区(模型/权限也不同)的两个会话必须同时运行, 不再互相排队"""
        other_ws = os.path.join(self.tmp, "workspace2")
        os.makedirs(other_ws, exist_ok=True)
        first = self.harness.create()
        other = self.harness.create(workspace=other_ws, model="deepseek-chat",
                                    permission="full-access")
        bar = threading.Barrier(2, timeout=15)

        def stream(messages, with_tools=True, tools=None):
            bar.wait()                      # 只有两个任务同时在跑才能通过
            yield {"_token": "ok"}
            yield _final_response("ok")

        old = A.call_api_stream
        A.call_api_stream = stream
        self.addCleanup(setattr, A, "call_api_stream", old)
        rid1 = self.harness.send(first["id"], "并行一")
        rid2 = self.harness.send(other["id"], "并行二")
        types1 = [e["type"] for e in self.harness.read_events(rid1, timeout=25)]
        types2 = [e["type"] for e in self.harness.read_events(rid2, timeout=25)]
        self.assertIn("run_done", types1)
        self.assertIn("run_done", types2)

    def test_same_workspace_still_queues(self):
        """同一工作区共享 .agent 文件, 仍串行"""
        a = self.harness.create()
        b = self.harness.create()
        lock = threading.Lock()
        running = []
        overlap = []

        def stream(messages, with_tools=True, tools=None):
            with lock:
                running.append(1)
                if len(running) > 1:
                    overlap.append(True)
            time.sleep(0.3)
            with lock:
                running.pop()
            yield {"_token": "ok"}
            yield _final_response("ok")

        old = A.call_api_stream
        A.call_api_stream = stream
        self.addCleanup(setattr, A, "call_api_stream", old)
        rid1 = self.harness.send(a["id"], "排队一")
        rid2 = self.harness.send(b["id"], "排队二")
        events = self.harness.read_events(rid1, timeout=25)
        self.assertIn("run_done", [e["type"] for e in events])
        self.assertIn("run_done", [e["type"] for e in self.harness.read_events(rid2, timeout=25)])
        self.assertEqual(overlap, [], "同工作区不应并行")
if __name__ == "__main__":
    unittest.main(verbosity=2)
