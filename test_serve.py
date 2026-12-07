"""本地服务的接口测试：在临时数据文件夹里启动服务、发请求、读回状态和磁盘上的文件。运行：python -m unittest test_serve"""
import json
import pathlib
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

import collect
import serve


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.data = self.tmp / "data"
        (self.tmp / "code").mkdir()
        collect.init_data(self.data, self.tmp / "no-notes.json")
        settings = json.loads((self.data / "settings.json").read_text(encoding="utf-8"))
        collect.write_json(self.data / "settings.json", {**settings, "roots": [str(self.tmp / "code")]})  # 不扫真实的 ~/Documents
        collect.write_json(self.data / "projects.json", {"moss": {"title": "Moss", "status": "active"}})
        self.server = serve.make_server(self.data, 0)  # 0 = 系统挑一个空闲端口
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def request(self, path, body=None, headers=None):
        """返回 (状态码, 响应体)；JSON 响应解析成对象。"""
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(req) as r:
                status, raw, ctype = r.status, r.read(), r.headers.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            status, raw, ctype = e.code, e.read(), e.headers.get("Content-Type", "")
        return status, json.loads(raw) if ctype.startswith("application/json") else raw.decode("utf-8")

    def files(self):
        return [(self.data / n).read_bytes() for n in ("projects.json", "events.jsonl")]

    def events(self):
        return [json.loads(line) for line in (self.data / "events.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_listens_on_localhost_only(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_state_rereads_events_appended_while_running(self):
        self.assertEqual(self.request("/api/state")[1]["events"], [])
        event = {"project": "moss", "at": "2026-12-07T09:30:00", "by": "claude", "type": "decision", "text": "先做移动端"}
        with open(self.data / "events.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")
        status, state = self.request("/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(state["events"], [event])
        self.assertEqual(state["projects"]["moss"]["status"], "active")

    def test_status_change_writes_project_event_and_static_page(self):
        status, body = self.request("/api/action", {"type": "statusChange", "project": "moss", "status": "paused", "reason": "等设计稿"})
        self.assertEqual(status, 200)
        self.assertEqual(body["state"]["projects"]["moss"]["status"], "paused")
        saved = json.loads((self.data / "projects.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["moss"]["status"], "paused")
        self.assertEqual(saved["moss"]["title"], "Moss")
        [event] = self.events()
        self.assertEqual({k: v for k, v in event.items() if k != "at"},
                         {"project": "moss", "by": "you", "type": "statusChange", "from": "active", "to": "paused", "reason": "等设计稿"})
        self.assertRegex(event["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d$")
        self.assertEqual(body["state"]["events"], [event])
        page = (self.data / "index.html").read_text(encoding="utf-8")
        self.assertIn('"status": "paused"', page)
        self.assertIn("等设计稿", page)

    def test_status_change_without_reason(self):
        status, _ = self.request("/api/action", {"type": "statusChange", "project": "moss", "status": "done"})
        self.assertEqual(status, 200)
        [event] = self.events()
        self.assertEqual((event["from"], event["to"]), ("active", "done"))
        self.assertNotIn("reason", event)

    def test_invalid_actions_return_error_and_change_nothing(self):
        before = self.files()
        for body, code in [
            ({"type": "statusChange", "project": "nope", "status": "paused"}, "unknownProject"),
            ({"type": "statusChange", "project": "moss", "status": "stalled"}, "badStatus"),
            ({"type": "statusChange", "project": "moss", "status": "paused", "reason": 3}, "badRequest"),
            ({"type": "rename", "project": "moss"}, "badRequest"),
            (["statusChange"], "badRequest"),
        ]:
            with self.subTest(body=body):
                self.assertEqual(self.request("/api/action", body), (400, {"error": code}))
        self.assertEqual(self.files(), before)
        self.assertFalse((self.data / "index.html").exists())

    def test_requests_from_other_sites_are_refused(self):
        before = self.files()
        ok = {"type": "statusChange", "project": "moss", "status": "paused"}
        # 别的网站用 text/plain 发表单不会触发浏览器的预检；DNS 重绑定时 Host 是别的域名
        self.assertEqual(self.request("/api/action", ok, {"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.request("/api/action", ok, {"Host": "evil.example:80"})[0], 403)
        self.assertEqual(self.request("/api/state", headers={"Host": "evil.example:80"})[0], 403)
        self.assertEqual(self.files(), before)

    def test_page_from_server_is_editable_and_static_page_is_not(self):
        status, page = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn('"served": true', page)
        self.request("/api/action", {"type": "statusChange", "project": "moss", "status": "paused"})
        self.assertNotIn('"served": true', (self.data / "index.html").read_text(encoding="utf-8"))

    def test_broken_data_file_is_reported_on_read(self):
        for text, detail in [("{bad", "Expecting property name"), ('{"moss": {"title": "Moss", "status": "stalled"}}', "stalled")]:
            with self.subTest(text=text):
                (self.data / "projects.json").write_text(text, encoding="utf-8")
                status, body = self.request("/api/state")
                self.assertEqual((status, body["error"]), (500, "dataError"))
                self.assertIn(detail, body["detail"])
                status, page = self.request("/")
                self.assertEqual(status, 500)
                self.assertIn(detail, page)

    def test_event_appended_by_hand_without_newline_stays_separate(self):
        (self.data / "events.jsonl").write_text('{"project": "moss", "type": "decision", "text": "手写"}', encoding="utf-8")
        self.request("/api/action", {"type": "statusChange", "project": "moss", "status": "paused"})
        self.assertEqual([e["type"] for e in self.events()], ["decision", "statusChange"])


if __name__ == "__main__":
    unittest.main()
