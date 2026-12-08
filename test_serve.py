"""本地服务的接口测试：在临时数据文件夹里启动服务、发请求、读回状态和磁盘上的文件。运行：python -m unittest test_serve"""
import http.client
import json
import pathlib
import shutil
import socket
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import collect
import serve


class FakeReleases(BaseHTTPRequestHandler):
    """假的 GitHub“最新 Release”接口：回 server.release（JSON），记下每个请求的路径和请求头。"""
    def do_GET(self):
        self.server.requests.append((self.path, dict(self.headers)))
        raw = json.dumps(self.server.release).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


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
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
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

    def project(self):
        return json.loads((self.data / "projects.json").read_text(encoding="utf-8"))["moss"]

    def strip_at(self, events):
        return [{k: v for k, v in e.items() if k != "at"} for e in events]

    def test_next_step_moves_on_when_the_first_todo_is_checked_off(self):
        todos = [{"text": t, "who": "you", "done": False} for t in ("定价", "写文案", "提交审核")]
        collect.write_json(self.data / "projects.json", {"moss": {"title": "Moss", "status": "active", "todos": todos}})
        self.assertEqual(self.request("/api/state")[1]["derived"]["moss"]["nextStep"]["text"], "定价")
        _, body = self.request("/api/action", {"type": "todoDone", "project": "moss", "text": "定价"})
        self.assertEqual(body["state"]["derived"]["moss"]["nextStep"]["text"], "写文案")
        self.assertEqual(body["state"]["doNow"], {"you": [{"project": "moss", "text": "写文案"}], "agent": []})
        self.assertIn('"doNow": {"you": [{"project": "moss", "text": "写文案"}]', (self.data / "index.html").read_text(encoding="utf-8"))  # 静态网页也有

    def test_a_blocking_todo_leaves_the_blockers_when_checked_off(self):
        collect.write_json(self.data / "projects.json", {"moss": {"title": "Moss", "status": "active", "todos": [
            {"text": "签协议", "who": "you", "done": False, "blocking": True}, {"text": "写文案", "who": "agent", "done": False}]}})
        state = self.request("/api/state")[1]
        self.assertEqual(state["blockers"]["you"], [{"project": "moss", "text": "签协议"}])
        self.assertEqual(state["derived"]["moss"]["waitingOn"], ["you"])
        _, body = self.request("/api/action", {"type": "todoDone", "project": "moss", "text": "签协议"})
        self.assertEqual(body["state"]["blockers"], {"you": [], "agent": [], "external": []})
        self.assertEqual(body["state"]["derived"]["moss"]["waitingOn"], [])
        self.assertEqual(self.project()["todos"][0], {"text": "签协议", "who": "you", "done": True, "blocking": True})

    def test_writing_or_finishing_a_next_step_is_no_longer_an_action(self):
        collect.write_json(self.data / "projects.json", {"moss": {"title": "Moss", "status": "active", "todos": [{"text": "定价", "who": "you", "done": False}]}})
        before = self.files()
        for action in ({"type": "setNextStep", "project": "moss", "text": "写登录页"}, {"type": "nextStepDone", "project": "moss"}):
            with self.subTest(action=action):
                self.assertEqual(self.request("/api/action", action), (400, {"error": "nextStepRemoved"}))  # 有专门的提示：下一步现在是排第一的待办
        self.assertEqual(self.files(), before)

    def test_old_next_step_done_events_are_still_served(self):
        event = {"project": "moss", "at": "2026-11-30T09:30:00", "by": "you", "type": "nextStepDone", "text": "写登录页"}
        with open(self.data / "events.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")
        state = self.request("/api/state")[1]
        self.assertEqual(state["events"], [event])
        self.assertEqual(state["derived"]["moss"]["latestEvent"], event)

    def test_checking_off_todo_and_milestone_records_events(self):
        collect.write_json(self.data / "projects.json", {"moss": {"title": "Moss", "status": "active",
            "milestones": [{"name": "MVP", "done": True}, {"name": "内测", "done": False}, {"name": "上线", "done": False}],
            "todos": [{"text": "买域名", "who": "you", "done": True}, {"text": "买域名", "who": "you", "done": False}, {"text": "写文档", "who": "claude", "done": False}]}})
        self.assertEqual(self.request("/api/action", {"type": "todoDone", "project": "moss", "text": "买域名"})[0], 200)
        status, body = self.request("/api/action", {"type": "milestoneDone", "project": "moss", "text": "内测"})
        self.assertEqual(status, 200)
        p = self.project()
        self.assertEqual([t["done"] for t in p["todos"]], [True, True, False])
        self.assertEqual(p["todos"][2], {"text": "写文档", "who": "claude", "done": False})
        self.assertEqual([m["done"] for m in p["milestones"]], [True, True, False])
        self.assertEqual(self.strip_at(self.events()), [
            {"project": "moss", "by": "you", "type": "todoDone", "text": "买域名"},
            {"project": "moss", "by": "you", "type": "milestoneDone", "text": "内测"}])
        self.assertEqual(body["state"]["projects"]["moss"]["milestones"], p["milestones"])

    def with_todos(self, *todos, **project):
        """把 moss 的待办换成这几条（由你办、没完成的写文字就行）。"""
        todos = [{"text": t, "who": "you", "done": False} if isinstance(t, str) else t for t in todos]
        collect.write_json(self.data / "projects.json", {"moss": {"title": "Moss", "status": "active", "todos": todos, **project}})

    def texts(self):
        return [t["text"] for t in self.project()["todos"]]

    def refused(self, cases):
        """每个操作都被拒绝并给出错误代码，项目和事件文件一个字节不变。"""
        before = self.files()
        for action, code in cases:
            with self.subTest(action=action):
                self.assertEqual(self.request("/api/action", action), (400, {"error": code}))
        self.assertEqual(self.files(), before)

    def test_adding_a_todo_puts_it_last_with_who_and_blocking(self):
        self.with_todos("定价")
        add = {"type": "todoAdd", "project": "moss"}
        self.assertEqual(self.request("/api/action", {**add, "text": " 修登录 ", "who": "agent"})[0], 200)
        self.assertEqual(self.request("/api/action", {**add, "text": "签协议", "who": "you", "blocking": True})[0], 200)
        status, body = self.request("/api/action", {**add, "text": "等平台审核", "who": "external", "blocking": False})
        self.assertEqual(status, 200)
        self.assertEqual(self.project()["todos"], [
            {"text": "定价", "who": "you", "done": False},
            {"text": "修登录", "who": "agent", "done": False},
            {"text": "签协议", "who": "you", "done": False, "blocking": True},
            {"text": "等平台审核", "who": "external", "done": False}])
        self.assertEqual(body["state"]["blockers"]["you"], [{"project": "moss", "text": "签协议"}])
        self.assertEqual(self.events(), [])  # 新增待办只是修改，不是事件

    def test_a_todo_with_the_text_of_a_finished_one_can_be_added_again(self):
        self.with_todos({"text": "备份", "who": "you", "done": True})
        self.assertEqual(self.request("/api/action", {"type": "todoAdd", "project": "moss", "text": "备份", "who": "you"})[0], 200)
        self.assertEqual([t["done"] for t in self.project()["todos"]], [True, False])

    def test_adding_an_empty_duplicate_or_malformed_todo_is_refused(self):
        self.with_todos("定价")
        add = {"type": "todoAdd", "project": "moss", "text": "写文案", "who": "you"}
        self.refused([
            ({**add, "text": "  "}, "emptyText"),
            ({**add, "text": " 定价 "}, "duplicateTodo"),
            ({**add, "who": "boss"}, "badWho"),
            ({k: v for k, v in add.items() if k != "who"}, "badWho"),
            ({**add, "blocking": "yes"}, "badRequest"),
            ({**add, "text": 3}, "badRequest"),
            ({**add, "project": "nope"}, "unknownProject"),
        ])

    def test_moving_a_todo_before_another_or_to_the_end(self):
        self.with_todos("定价", {"text": "旧事", "who": "you", "done": True}, "写文案", "提交审核")
        move = {"type": "todoMove", "project": "moss"}
        status, body = self.request("/api/action", {**move, "text": "提交审核", "before": "定价"})
        self.assertEqual(status, 200)
        self.assertEqual(self.texts(), ["提交审核", "定价", "旧事", "写文案"])
        self.assertEqual(body["state"]["derived"]["moss"]["nextStep"]["text"], "提交审核")  # 拖到最前就成了下一步
        self.assertEqual(self.request("/api/action", {**move, "text": "提交审核"})[0], 200)  # 不写 before：移到最后
        self.assertEqual(self.texts(), ["定价", "旧事", "写文案", "提交审核"])
        self.assertEqual(self.request("/api/action", {**move, "text": "定价", "before": "提交审核"})[0], 200)
        self.assertEqual(self.texts(), ["旧事", "写文案", "定价", "提交审核"])
        self.assertEqual(self.request("/api/state")[1]["projects"]["moss"]["todos"], self.project()["todos"])  # 刷新后顺序保留
        self.assertEqual(self.events(), [])

    def test_moving_a_todo_that_is_missing_or_done_is_refused(self):
        self.with_todos("定价", {"text": "旧事", "who": "you", "done": True}, "写文案")
        move = {"type": "todoMove", "project": "moss", "text": "写文案", "before": "定价"}
        self.refused([
            ({**move, "text": "没有这条"}, "unknownItem"),
            ({**move, "text": "旧事"}, "unknownItem"),
            ({**move, "before": "没有这条"}, "unknownItem"),
            ({**move, "before": "写文案"}, "unknownItem"),
            ({**move, "before": 2}, "badRequest"),
            ({**move, "project": "nope"}, "unknownProject"),
        ])

    def test_toggling_blocking_changes_the_blockers_and_who_the_project_waits_on(self):
        self.with_todos("定价", {"text": "修登录", "who": "agent", "done": False})
        mark = {"type": "todoBlocking", "project": "moss", "text": "修登录"}
        status, body = self.request("/api/action", {**mark, "blocking": True})
        self.assertEqual(status, 200)
        self.assertEqual(body["state"]["blockers"]["agent"], [{"project": "moss", "text": "修登录"}])
        self.assertEqual(body["state"]["derived"]["moss"]["waitingOn"], ["agent"])
        self.assertEqual(self.project()["todos"][1], {"text": "修登录", "who": "agent", "done": False, "blocking": True})
        _, body = self.request("/api/action", {**mark, "blocking": False})
        self.assertEqual(body["state"]["blockers"]["agent"], [])
        self.assertEqual(body["state"]["derived"]["moss"]["waitingOn"], [])
        self.assertFalse(self.project()["todos"][1]["blocking"])
        self.assertEqual(self.texts(), ["定价", "修登录"])
        self.assertEqual(self.events(), [])

    def test_toggling_blocking_on_a_missing_todo_or_without_a_boolean_is_refused(self):
        self.with_todos("定价")
        mark = {"type": "todoBlocking", "project": "moss", "text": "定价", "blocking": True}
        self.refused([
            ({**mark, "text": "没有这条"}, "unknownItem"),
            ({**mark, "blocking": "yes"}, "badRequest"),
            ({k: v for k, v in mark.items() if k != "blocking"}, "badRequest"),
            ({**mark, "project": "nope"}, "unknownProject"),
        ])

    def three_projects(self):
        todo = lambda text: [{"text": text, "who": "you", "done": False}]
        collect.write_json(self.data / "projects.json", {
            "fern": {"title": "Fern", "status": "paused", "todos": todo("画图标")},
            "moss": {"title": "Moss", "status": "active", "todos": todo("定价")},
            "reed": {"title": "Reed", "status": "active", "todos": todo("写文案")}})

    def test_project_order_sets_the_focus_and_do_now_follows(self):
        self.three_projects()
        self.assertEqual(self.request("/api/state")[1]["activeOrder"], ["moss", "reed"])
        status, body = self.request("/api/action", {"type": "projectOrder", "order": ["reed", "moss"]})
        self.assertEqual(status, 200)
        self.assertEqual(body["state"]["activeOrder"], ["reed", "moss"])
        self.assertEqual([f["text"] for f in body["state"]["doNow"]["you"]], ["写文案", "定价"])
        self.assertEqual(self.settings_file()["activeOrder"], ["reed", "moss"])
        self.assertEqual(self.request("/api/state")[1]["activeOrder"], ["reed", "moss"])  # 刷新后保留
        self.assertEqual(self.events(), [])

    def test_project_order_saves_only_active_projects_once_each(self):
        self.three_projects()
        _, body = self.request("/api/action", {"type": "projectOrder", "order": ["reed", "fern", "reed", "moss", "moss"]})  # fern 是暂停的
        self.assertEqual(self.settings_file()["activeOrder"], ["reed", "moss"])
        self.assertEqual(body["state"]["activeOrder"], ["reed", "moss"])

    def test_project_order_only_takes_existing_projects(self):
        self.three_projects()
        before = (self.data / "settings.json").read_bytes()
        self.refused([
            ({"type": "projectOrder", "order": ["reed", "gone"]}, "unknownProject"),
            ({"type": "projectOrder", "order": "reed"}, "badRequest"),
            ({"type": "projectOrder", "order": ["reed", 3]}, "badRequest"),
            ({"type": "projectOrder"}, "badRequest"),
            ({"type": "settings", "activeOrder": ["reed"]}, "badRequest"),  # 只能走上面的操作，那里才校验项目
        ])
        self.assertEqual((self.data / "settings.json").read_bytes(), before)

    def test_a_project_that_becomes_active_again_goes_last(self):
        self.three_projects()
        for order in (["reed", "moss"], ["fern", "reed", "moss"]):  # 第二种：它暂停之前排在最前
            with self.subTest(order=order):
                self.request("/api/action", {"type": "projectOrder", "order": order})
                self.request("/api/action", {"type": "statusChange", "project": "fern", "status": "paused"})
                _, body = self.request("/api/action", {"type": "statusChange", "project": "fern", "status": "active"})
                self.assertEqual(body["state"]["activeOrder"], ["reed", "moss", "fern"])

    # ---------- 项目和里程碑的增删改（docs/adr/0006） ----------

    def act(self, **action):
        return self.request("/api/action", action)

    def saved(self):
        return json.loads((self.data / "projects.json").read_text(encoding="utf-8"))

    def git_repo(self, name):
        path = self.tmp / "code" / name
        path.mkdir(parents=True)
        subprocess.run(["git", "init", "-q"], cwd=path, check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "c"], cwd=path, check=True)
        return path

    def test_creating_a_project_gives_it_a_stable_id_and_records_an_event(self):
        status, body = self.act(type="projectCreate", title=" Cat Shop ", tagline="卖猫粮")
        self.assertEqual(status, 200)
        self.assertEqual(body["state"]["projects"]["cat-shop"]["title"], "Cat Shop")
        self.assertEqual(self.saved()["cat-shop"], {"title": "Cat Shop", "tagline": "卖猫粮", "status": "idea", "paths": [], "milestones": [], "todos": []})
        self.act(type="projectCreate", title="Cat shop")
        self.act(type="projectCreate", title="生命测试", status="paused")
        ids = list(self.saved())
        self.assertEqual(ids[:3], ["moss", "cat-shop", "cat-shop-2"])
        self.assertRegex(ids[3], r"^p-[0-9a-f]{6}$")  # 中文名称也能生成 id
        self.assertEqual(self.saved()[ids[3]]["status"], "paused")
        self.assertEqual(self.strip_at(self.events())[0], {"project": "cat-shop", "by": "you", "type": "projectCreated", "text": "Cat Shop"})

    def test_creating_a_project_from_a_repo_links_it(self):
        repo = self.git_repo("cat")
        status, body = self.act(type="projectCreate", title="cat", paths=[str(repo)], status="active")
        self.assertEqual(status, 200)
        self.assertEqual(body["state"]["projects"]["cat"]["paths"], [str(repo)])
        self.assertEqual(body["state"]["unassigned"], [])
        self.assertEqual(body["state"]["activeOrder"], ["moss", "cat"])

    def test_renaming_records_an_event_and_editing_the_tagline_does_not(self):
        self.act(type="projectEdit", project="moss", tagline="一句话")
        self.assertEqual(self.events(), [])
        status, body = self.act(type="projectEdit", project="moss", title="Moss 2")
        self.assertEqual(status, 200)
        self.assertEqual(self.saved()["moss"]["title"], "Moss 2")
        self.assertEqual(self.saved()["moss"]["tagline"], "一句话")
        self.assertEqual(self.strip_at(self.events()), [{"project": "moss", "by": "you", "type": "projectRenamed", "from": "Moss", "to": "Moss 2"}])

    def test_deleting_a_project_frees_its_repos_and_keeps_its_events(self):
        repo = self.git_repo("moss")
        self.act(type="pathAdd", project="moss", path=str(repo))
        self.act(type="decision", project="moss", text="先做移动端")
        self.act(type="projectOrder", order=["moss"])
        status, body = self.act(type="projectDelete", project="moss")
        self.assertEqual(status, 200)
        self.assertEqual(self.saved(), {})
        self.assertEqual([r["name"] for r in body["state"]["unassigned"]], ["moss"])
        self.assertEqual(body["state"]["settings"]["activeOrder"], [])
        self.assertEqual([e["type"] for e in self.events()], ["pathLinked", "decision", "projectDeleted"])
        self.assertEqual(self.events()[-1]["text"], "Moss")

    def test_linking_a_repo_moves_its_whole_worktree_group_from_another_project(self):
        app = self.git_repo("app")
        wt = self.tmp / "code" / "app-wt"
        subprocess.run(["git", "worktree", "add", "-q", str(wt), "-b", "wt"], cwd=app, check=True)
        self.act(type="projectCreate", title="Other", paths=[str(app)])
        status, body = self.act(type="pathAdd", project="moss", path=str(wt))
        self.assertEqual(status, 200)
        self.assertEqual(self.saved()["other"]["paths"], [])
        self.assertEqual(self.saved()["moss"]["paths"], [str(wt)])
        self.assertEqual({r["name"]: r["projects"] for r in body["state"]["repos"]}, {"app": ["moss"], "app-wt": ["moss"]})
        moves = [(e["project"], e["type"]) for e in self.events()[1:]]
        self.assertEqual(moves, [("other", "pathUnlinked"), ("moss", "pathLinked")])

    def test_unlinking_a_path(self):
        folder = self.tmp / "notes"
        folder.mkdir()
        self.act(type="pathAdd", project="moss", path=str(folder))
        status, _ = self.act(type="pathRemove", project="moss", path=str(folder))
        self.assertEqual(status, 200)
        self.assertEqual(self.saved()["moss"]["paths"], [])
        self.assertEqual([(e["type"], e["text"]) for e in self.events()], [("pathLinked", str(folder)), ("pathUnlinked", str(folder))])

    def test_milestones_can_be_added_renamed_and_removed(self):
        self.act(type="milestoneAdd", project="moss", name="内测")
        self.act(type="milestoneAdd", project="moss", name="上架")
        self.act(type="milestoneRename", project="moss", name="内测", to="公测")
        self.act(type="milestoneDelete", project="moss", name="上架")
        self.assertEqual(self.saved()["moss"]["milestones"], [{"name": "公测", "done": False}])
        self.assertEqual(self.strip_at(self.events()), [
            {"project": "moss", "by": "you", "type": "milestoneAdded", "text": "内测"},
            {"project": "moss", "by": "you", "type": "milestoneAdded", "text": "上架"},
            {"project": "moss", "by": "you", "type": "milestoneRenamed", "from": "内测", "to": "公测"},
            {"project": "moss", "by": "you", "type": "milestoneRemoved", "text": "上架"},
        ])

    def test_a_recreated_project_does_not_inherit_the_deleted_ones_timeline(self):
        self.act(type="projectCreate", title="Docs")
        self.act(type="projectDelete", project="docs")
        status, body = self.act(type="projectCreate", title="Docs")
        self.assertEqual(status, 200)
        self.assertEqual(list(self.saved()), ["moss", "docs-2"])
        self.assertEqual(body["state"]["derived"]["docs-2"]["latestEvent"]["type"], "projectCreated")

    def test_linking_a_folder_inside_a_repo_leaves_the_repo_where_it_is(self):
        mono = self.git_repo("mono")
        (mono / "docs").mkdir()
        self.act(type="pathAdd", project="moss", path=str(mono))
        status, _ = self.act(type="projectCreate", title="Docs", paths=[str(mono / "docs")])
        self.assertEqual(status, 200)
        self.assertEqual(self.saved()["moss"]["paths"], [str(mono)])
        self.assertNotIn("pathUnlinked", [e["type"] for e in self.events()])

    def test_invalid_project_edits_are_refused_and_change_nothing(self):
        self.act(type="milestoneAdd", project="moss", name="内测")
        before = self.files()
        for body, code in [
            ({"type": "projectCreate", "title": "  "}, "emptyText"),
            ({"type": "projectCreate", "title": "x", "status": "stalled"}, "badStatus"),
            ({"type": "projectCreate", "title": "x", "paths": "D:/x"}, "badRequest"),
            ({"type": "projectCreate", "title": "x", "paths": [str(self.tmp / "nope")]}, "badFolder"),
            ({"type": "projectEdit", "project": "moss", "title": " "}, "emptyText"),
            ({"type": "projectEdit", "project": "nope", "title": "x"}, "unknownProject"),
            ({"type": "projectDelete", "project": "nope"}, "unknownProject"),
            ({"type": "pathAdd", "project": "moss", "path": str(self.tmp / "nope")}, "badFolder"),
            ({"type": "pathRemove", "project": "moss", "path": "D:/never-linked"}, "unknownItem"),
            ({"type": "milestoneAdd", "project": "moss", "name": "内测"}, "duplicateItem"),
            ({"type": "milestoneAdd", "project": "moss", "name": ""}, "emptyText"),
            ({"type": "milestoneRename", "project": "moss", "name": "没有", "to": "x"}, "unknownItem"),
            ({"type": "milestoneRename", "project": "moss", "name": "内测", "to": " "}, "emptyText"),
            ({"type": "milestoneDelete", "project": "moss", "name": "没有"}, "unknownItem"),
        ]:
            with self.subTest(body=body):
                self.assertEqual(self.request("/api/action", body)[0], 400)
                self.assertEqual(self.request("/api/action", body)[1]["error"], code)
        self.assertEqual(self.files(), before)

    def test_decision_records_event_with_optional_reason(self):
        before = self.project()
        self.assertEqual(self.request("/api/action", {"type": "decision", "project": "moss", "text": "砍掉安卓版", "reason": "没人用"})[0], 200)
        self.assertEqual(self.request("/api/action", {"type": "decision", "project": "moss", "text": "先做网页版"})[0], 200)
        self.assertEqual(self.project(), before)
        self.assertEqual(self.strip_at(self.events()), [
            {"project": "moss", "by": "you", "type": "decision", "text": "砍掉安卓版", "reason": "没人用"},
            {"project": "moss", "by": "you", "type": "decision", "text": "先做网页版"}])

    def test_actions_reuse_the_last_scan_and_page_loads_rescan(self):
        self.request("/api/state")
        (self.tmp / "code" / "late").mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.tmp / "code" / "late", check=True, capture_output=True)
        _, body = self.request("/api/action", {"type": "decision", "project": "moss", "text": "x"})
        self.assertEqual(body["state"]["repos"], [])  # 写操作不重新扫描仓库，点一下不用等几秒
        self.assertEqual([r["name"] for r in self.request("/api/state")[1]["repos"]], ["late"])

    def test_page_load_waits_for_a_write_in_progress(self):
        """读数据时可能写回（旧格式转换），所以打开页面也要等正在进行的写入。"""
        done = threading.Event()
        with serve.LOCK:
            reader = threading.Thread(target=lambda: (self.request("/api/state"), done.set()), daemon=True)
            reader.start()
            self.assertFalse(done.wait(0.5))
        self.assertTrue(done.wait(10))

    def test_page_reload_after_language_change_reuses_the_last_scan(self):
        self.request("/api/state")
        (self.tmp / "code" / "late").mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.tmp / "code" / "late", check=True, capture_output=True)
        self.assertNotIn('"late"', self.request("/?cached")[1])  # 只换语言：不用再等一次扫描
        self.assertIn('"stale": false', self.request("/?cached")[1])

    def test_page_opens_on_the_last_scan_and_says_it_is_stale(self):
        """打开页面不等扫描：先用上次的结果，标上 stale，页面再去 /api/state 拿新的。服务启动后的第一次没有上次，只能现扫。"""
        self.assertIn('"stale": false', self.request("/")[1])
        (self.tmp / "code" / "late").mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.tmp / "code" / "late", check=True, capture_output=True)
        page = self.request("/")[1]
        self.assertNotIn('"late"', page)
        self.assertIn('"stale": true', page)
        self.assertEqual([r["name"] for r in self.request("/api/state")[1]["repos"]], ["late"])
        self.assertIn('"late"', self.request("/")[1])  # 下一次打开用的就是刚才那次扫描

    def test_invalid_actions_return_error_and_change_nothing(self):
        before = self.files()
        for body, code in [
            ({"type": "statusChange", "project": "nope", "status": "paused"}, "unknownProject"),
            ({"type": "statusChange", "project": "moss", "status": "stalled"}, "badStatus"),
            ({"type": "statusChange", "project": "moss", "status": "paused", "reason": 3}, "badRequest"),
            ({"type": "rename", "project": "moss"}, "badRequest"),
            ({"type": "todoDone", "project": "moss", "text": "没有这条"}, "unknownItem"),
            ({"type": "milestoneDone", "project": "moss", "text": ""}, "unknownItem"),
            ({"type": "decision", "project": "moss", "text": "  "}, "emptyText"),
            ({"type": "decision", "project": "nope", "text": "x"}, "unknownProject"),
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

    def raw_post(self, headers, body=b""):
        """手写请求头发 POST（urllib 总会自己补 Content-Length），返回 (状态码, 响应体)。"""
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=5)
        self.addCleanup(conn.close)
        conn.putrequest("POST", "/api/action", skip_accept_encoding=True)
        for k, v in {"Content-Type": "application/json", **headers}.items():
            conn.putheader(k, v)
        conn.endheaders(body)
        r = conn.getresponse()
        return r.status, json.loads(r.read())

    def test_missing_negative_or_too_large_content_length_is_refused(self):
        before = self.files()
        ok = json.dumps({"type": "statusChange", "project": "moss", "status": "paused"}).encode("utf-8")
        self.assertEqual(self.raw_post({}, ok), (400, {"error": "badRequest"}))
        self.assertEqual(self.raw_post({"Content-Length": "-1"}, ok), (400, {"error": "badRequest"}))
        self.assertEqual(self.raw_post({"Content-Length": "abc"}, ok), (400, {"error": "badRequest"}))
        self.assertEqual(self.raw_post({"Content-Length": str(serve.MAX_BODY + 1)}, ok), (413, {"error": "tooLarge"}))
        self.assertEqual(self.files(), before)
        self.assertEqual(self.raw_post({"Content-Length": str(len(ok))}, ok)[0], 200)

    def test_query_string_is_ignored(self):
        self.assertEqual(self.request("/?x=1")[0], 200)
        self.assertEqual(self.request("/api/state?x=1")[1]["projects"]["moss"]["title"], "Moss")
        status, _ = self.request("/api/action?x=1", {"type": "statusChange", "project": "moss", "status": "paused"})
        self.assertEqual(status, 200)

    def test_page_and_api_are_not_cached(self):
        for path, body in [("/", None), ("/api/state", None), ("/api/action", {"type": "decision", "project": "moss", "text": "x"})]:
            with self.subTest(path=path):
                req = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode("utf-8"),
                                             headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req) as r:
                    self.assertEqual(r.headers["Cache-Control"], "no-store")

    def test_imported_notice_is_only_in_the_first_state(self):
        server = serve.make_server(self.data, 0, imported=True)  # 启动时刚导入了旧的 notes.json
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_address[1]}"
        self.assertIn('"imported": true', self.request("/")[1])
        self.assertFalse(self.request("/api/state")[1]["imported"])
        self.assertFalse(self.request("/api/action", {"type": "decision", "project": "moss", "text": "x"})[1]["state"]["imported"])
        self.assertIn('"imported": false', (self.data / "index.html").read_text(encoding="utf-8"))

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

    def settings_file(self):
        return json.loads((self.data / "settings.json").read_text(encoding="utf-8"))

    def test_settings_are_saved_and_survive_a_restart(self):
        changes = {"boardName": " 我的看板 ", "language": "zh-TW", "activeLimit": 5, "stalledDays": 7,
                   "roots": [str(self.tmp / "code"), " "], "owners": ["alice", " bob ", ""]}
        status, body = self.request("/api/action", {"type": "settings", **changes})
        self.assertEqual(status, 200)
        expected = {"boardName": "我的看板", "language": "zh-TW", "activeLimit": 5, "stalledDays": 7,
                    "roots": [str(self.tmp / "code")], "owners": ["alice", "bob"]}
        self.assertEqual({k: body["state"]["settings"][k] for k in expected}, expected)
        self.assertEqual({k: self.settings_file()[k] for k in expected}, expected)
        self.assertTrue(self.settings_file()["autoCheckUpdates"])  # 没改的键保留
        restarted = serve.make_server(self.data, 0)
        self.addCleanup(restarted.server_close)
        self.assertEqual({k: restarted.state(rescan=True)["settings"][k] for k in expected}, expected)
        self.assertEqual(self.events(), [])  # 改设置不是事件

    def test_saving_only_some_settings_keeps_the_rest(self):
        self.request("/api/action", {"type": "settings", "activeLimit": 2})
        self.assertEqual(self.request("/api/action", {"type": "settings", "language": ""})[0], 200)
        self.assertEqual((self.settings_file()["activeLimit"], self.settings_file()["language"]), (2, ""))

    def test_invalid_settings_are_rejected_with_a_reason_and_change_nothing(self):
        before = (self.data / "settings.json").read_bytes()
        missing = str(self.tmp / "nope")
        for body, error in [
            ({"activeLimit": 0}, {"error": "badLimit"}),
            ({"activeLimit": True}, {"error": "badLimit"}),
            ({"activeLimit": 2.5}, {"error": "badLimit"}),
            ({"stalledDays": 0}, {"error": "badDays"}),
            ({"stalledDays": 36501}, {"error": "badDays"}),
            ({"stalledDays": "7"}, {"error": "badDays"}),
            ({"roots": [str(self.tmp / "code"), missing]}, {"error": "badFolder", "detail": missing}),
            ({"roots": str(self.tmp / "code")}, {"error": "badRequest"}),
            ({"owners": ["a", 3]}, {"error": "badRequest"}),
            ({"language": "fr"}, {"error": "badRequest"}),
            ({"boardName": None}, {"error": "badRequest"}),
            ({"lastUpdateCheck": "x"}, {"error": "badRequest"}),
        ]:
            with self.subTest(body=body):
                self.assertEqual(self.request("/api/action", {"type": "settings", **body}), (400, error))
        self.assertEqual((self.data / "settings.json").read_bytes(), before)

    def make_repo(self, name, origin=None):
        repo = self.tmp / "code" / name
        repo.mkdir(parents=True)
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True, capture_output=True)
        if origin:
            subprocess.run(["git", "remote", "add", "origin", origin], cwd=repo, check=True, capture_output=True)
        return repo

    def test_changing_roots_or_owners_rescans(self):
        self.request("/api/state")
        other = self.tmp / "other"
        other.mkdir()
        (other / "late").mkdir()
        subprocess.run(["git", "init", "-q"], cwd=other / "late", check=True, capture_output=True)
        self.make_repo("lib", "https://github.com/someone/lib.git")
        # 只改上限：用上次的扫描结果，code 里新建的 lib 还看不到
        _, body = self.request("/api/action", {"type": "settings", "activeLimit": 4})
        self.assertEqual(body["state"]["repos"], [])
        _, body = self.request("/api/action", {"type": "settings", "roots": [str(self.tmp / "code"), str(other)]})
        self.assertEqual(sorted(r["name"] for r in body["state"]["repos"]), ["late", "lib"])
        _, body = self.request("/api/action", {"type": "settings", "owners": ["me"]})
        self.assertEqual([r["name"] for r in body["state"]["others"]], ["lib"])
        self.assertEqual([r["name"] for r in body["state"]["repos"]], ["late"])

    def test_changing_limit_or_stalled_days_recomputes_needs_review(self):
        recent = (collect.datetime.datetime.now() - collect.datetime.timedelta(days=5)).isoformat(timespec="seconds")
        collect.write_json(self.data / "projects.json", {
            pid: {"title": pid, "status": "active", "todos": [{"text": "x", "who": "you", "done": False}]} for pid in ("a", "b")})
        with open(self.data / "events.jsonl", "w", encoding="utf-8") as f:
            for pid in ("a", "b"):
                f.write(json.dumps({"project": pid, "at": recent, "by": "you", "type": "decision", "text": "y"}) + "\n")
        self.assertEqual(self.request("/api/state")[1]["needsReview"], [])
        _, body = self.request("/api/action", {"type": "settings", "activeLimit": 1})
        self.assertEqual(body["state"]["needsReview"], [{"project": p, "reasons": ["overLimit"]} for p in ("a", "b")])
        _, body = self.request("/api/action", {"type": "settings", "activeLimit": 2, "stalledDays": 3})
        self.assertEqual(body["state"]["needsReview"], [{"project": p, "reasons": ["stalled"]} for p in ("a", "b")])

    def test_event_appended_by_hand_without_newline_stays_separate(self):
        (self.data / "events.jsonl").write_text('{"project": "moss", "type": "decision", "text": "手写"}', encoding="utf-8")
        self.request("/api/action", {"type": "statusChange", "project": "moss", "status": "paused"})
        self.assertEqual([e["type"] for e in self.events()], ["decision", "statusChange"])

    def fake_releases(self, tag, body="新功能"):
        """启动假的 Release 服务，让被测服务去查它。"""
        fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeReleases)
        fake.release = {"tag_name": tag, "body": body, "zipball_url": "https://example.com/v.zip", "html_url": "https://example.com/r"}
        fake.requests = []
        threading.Thread(target=fake.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(fake.server_close)
        self.addCleanup(fake.shutdown)
        self.server.update_url = f"http://127.0.0.1:{fake.server_address[1]}/repos/x/y/releases/latest"
        return fake

    def check(self, auto=False):
        return self.request("/api/check-updates", {"auto": auto})

    def test_check_finds_a_newer_version_and_saves_the_result(self):
        self.fake_releases("v9.0.0", "- 看板更快")
        status, body = self.check()
        self.assertEqual(status, 200)
        state = body["state"]
        self.assertEqual(state["version"], collect.VERSION)
        self.assertTrue(state["updateAvailable"])
        last = state["settings"]["lastUpdateCheck"]
        self.assertEqual((last["ok"], last["latest"], last["notes"], last["zip"]), (True, "9.0.0", "- 看板更快", "https://example.com/v.zip"))
        self.assertRegex(last["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d$")
        self.assertEqual(self.settings_file()["lastUpdateCheck"], last)
        self.assertEqual(self.request("/api/state")[1]["settings"]["lastUpdateCheck"], last)

    def test_check_says_up_to_date_when_latest_is_the_current_version(self):
        self.fake_releases("v" + collect.VERSION)
        state = self.check()[1]["state"]
        self.assertFalse(state["updateAvailable"])
        self.assertEqual((state["settings"]["lastUpdateCheck"]["ok"], state["settings"]["lastUpdateCheck"]["latest"]), (True, collect.VERSION))

    def test_versions_compare_as_numbers(self):
        fake = self.fake_releases("v0.10.0")
        with mock.patch.object(collect, "VERSION", "0.9.0"):
            self.assertTrue(self.check()[1]["state"]["updateAvailable"])
        fake.release["tag_name"] = "v0.9.0"
        with mock.patch.object(collect, "VERSION", "0.10.0"):
            self.assertFalse(self.check()[1]["state"]["updateAvailable"])

    def test_network_failure_or_bad_reply_is_saved_as_a_failed_check(self):
        with socket.socket() as s:  # 拿一个空闲端口再关掉：连过去会被拒绝
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.server.update_url = f"http://127.0.0.1:{port}/latest"
        status, body = self.check()
        self.assertEqual(status, 200)
        last = body["state"]["settings"]["lastUpdateCheck"]
        self.assertEqual(set(last), {"at", "ok"})
        self.assertFalse(last["ok"])
        self.assertFalse(body["state"]["updateAvailable"])
        self.assertEqual(self.settings_file()["lastUpdateCheck"], last)
        fake = self.fake_releases("not-a-version")
        self.assertFalse(self.check()[1]["state"]["settings"]["lastUpdateCheck"]["ok"])
        fake.release = ["x"]
        self.assertFalse(self.check()[1]["state"]["settings"]["lastUpdateCheck"]["ok"])

    def test_auto_check_runs_at_most_once_a_day_and_check_now_always_runs(self):
        fake = self.fake_releases("v9.0.0")
        first = self.check(auto=True)[1]["state"]["settings"]["lastUpdateCheck"]
        self.assertEqual(len(fake.requests), 1)
        self.assertEqual(self.check(auto=True)[1]["state"]["settings"]["lastUpdateCheck"], first)
        self.assertEqual(len(fake.requests), 1)
        self.check()
        self.assertEqual(len(fake.requests), 2)
        yesterday = (collect.datetime.datetime.now() - collect.datetime.timedelta(days=1)).isoformat(timespec="seconds")
        collect.write_json(self.data / "settings.json", {**self.settings_file(), "lastUpdateCheck": {**first, "at": yesterday}})
        self.check(auto=True)
        self.assertEqual(len(fake.requests), 3)

    def test_auto_check_off_never_goes_online_but_check_now_works(self):
        fake = self.fake_releases("v9.0.0")
        self.assertEqual(self.request("/api/action", {"type": "settings", "autoCheckUpdates": False})[0], 200)
        self.assertFalse(self.settings_file()["autoCheckUpdates"])
        status, body = self.check(auto=True)
        self.assertEqual(status, 200)
        self.assertIsNone(body["state"]["settings"]["lastUpdateCheck"])
        self.assertEqual(fake.requests, [])
        self.assertTrue(self.check()[1]["state"]["updateAvailable"])
        self.assertEqual(len(fake.requests), 1)

    def test_check_request_carries_no_local_information(self):
        fake = self.fake_releases("v9.0.0")
        self.check()
        [(path, headers)] = fake.requests
        self.assertEqual(path, "/repos/x/y/releases/latest")  # 没有查询参数
        self.assertEqual(headers["User-Agent"], "project-panorama")  # 不是 Python-urllib/3.x，不带 Python 版本
        self.assertLessEqual(set(headers), {"Host", "User-Agent", "Accept", "Accept-Encoding", "Connection"})

    def test_update_url_comes_from_argument_then_environment(self):
        with mock.patch.dict("os.environ", {serve.UPDATE_URL_ENV: "http://127.0.0.1:1/env"}):
            for url, expected in [(None, "http://127.0.0.1:1/env"), ("http://127.0.0.1:1/arg", "http://127.0.0.1:1/arg")]:
                s = serve.make_server(self.data, 0, update_url=url)
                s.server_close()
                self.assertEqual(s.update_url, expected)
        with mock.patch.dict("os.environ", clear=True):
            s = serve.make_server(self.data, 0)
            s.server_close()
            self.assertEqual(s.update_url, "https://api.github.com/repos/sunsunosamu/project-panorama/releases/latest")

    def test_invalid_check_requests_are_rejected(self):
        before = (self.data / "settings.json").read_bytes()
        for body in [{"auto": "yes"}, ["auto"]]:
            with self.subTest(body=body):
                self.assertEqual(self.request("/api/check-updates", body), (400, {"error": "badRequest"}))
        self.assertEqual(self.request("/api/action", {"type": "settings", "autoCheckUpdates": "no"}), (400, {"error": "badRequest"}))
        self.assertEqual((self.data / "settings.json").read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
