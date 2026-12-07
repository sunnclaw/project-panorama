#!/usr/bin/env python3
"""本地服务：只监听 127.0.0.1，提供看板页面，并把页面上的编辑写回数据文件夹（见 docs/adr/0002）。

用法：
  python3 serve.py                 用 ~/.project-panorama/，启动后打开浏览器
  python3 serve.py --data <路径>    换一个数据文件夹
  python3 serve.py --port <端口>    换一个端口，默认 8765

接口（每次请求都重新读数据文件，所以 Claude 直接改文件也能马上看到）：
  GET  /            看板页面，可以编辑；重新扫描仓库
  GET  /api/state   完整状态：设置、项目、事件、扫描结果，和静态网页里的数据一样；重新扫描仓库
  POST /api/action  执行一个操作，请求体是 JSON；成功返回 {"state": 完整状态}，失败返回 400 和 {"error": 错误代码}
                    扫描结果用上次的：操作只改项目和事件，不用每点一下都等几秒扫描；改了扫描的文件夹或账号时才重新扫描
"""
import argparse
import json
import os
import pathlib
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import collect

HOST = "127.0.0.1"
PORT = 8765


class ActionError(Exception):
    """操作不合法。args[0] 是错误代码，页面按 strings.json 里的 error.<代码> 显示；args[1] 可选，是附带的说明（比如不存在的文件夹）。"""


def target(data_dir, action, *fields):
    """校验操作里的项目 id 和各个字符串字段，返回 (全部项目, 项目 id, 字段值...)；字段值去掉首尾空白，缺的当成空。"""
    _, projects, _ = collect.load_data(data_dir)
    pid = action.get("project")
    if not isinstance(pid, str) or pid not in projects:
        raise ActionError("unknownProject")
    values = [action.get(f, "") for f in fields]
    if not all(isinstance(v, str) for v in values):
        raise ActionError("badRequest")
    return (projects, pid, *(v.strip() for v in values))


def save(data_dir, projects, pid, **changes):
    collect.write_json(data_dir / collect.PROJECTS, {**projects, pid: {**projects[pid], **changes}})


def record(data_dir, pid, type, reason="", **content):
    """追加一条记录人是“你”的事件；原因为空就不写这个键。"""
    event = {"project": pid, "at": collect.datetime.datetime.now().isoformat(timespec="seconds"), "by": "you", "type": type, **content}
    collect.append_event(data_dir, {**event, "reason": reason} if reason else event)


def status_change(data_dir, action):
    """改状态：{"type": "statusChange", "project": id, "status": 五种之一, "reason": 可选}。状态没变时什么也不写。"""
    projects, pid, reason = target(data_dir, action, "reason")
    to = action.get("status")
    if to not in collect.STATUSES:
        raise ActionError("badStatus")
    old = projects[pid]["status"]
    if to == old:
        return
    save(data_dir, projects, pid, status=to)
    record(data_dir, pid, "statusChange", reason, **{"from": old, "to": to})


def set_next_step(data_dir, action):
    """写或改下一步：{"type": "setNextStep", "project": id, "text": 新的下一步，可以为空}。只改文字，不产生事件。"""
    projects, pid, text = target(data_dir, action, "text")
    save(data_dir, projects, pid, nextStep=text)


def next_step_done(data_dir, action):
    """完成下一步：{"type": "nextStepDone", "project": id, "reason": 可选}。记一条事件，下一步清空，页面接着问新的下一步。"""
    projects, pid, reason = target(data_dir, action, "reason")
    done = projects[pid]["nextStep"].strip()
    if not done:
        raise ActionError("noNextStep")
    save(data_dir, projects, pid, nextStep="")
    record(data_dir, pid, "nextStepDone", reason, text=done)


def check_off(field, key, event_type):
    """勾掉一项：{"type": ..., "project": id, "text": 这一项的文字, "reason": 可选}。
    按文字认第一个没完成的那项，不按序号：Claude 同时增删了条目，序号会错位。"""
    def act(data_dir, action):
        projects, pid, text, reason = target(data_dir, action, "text", "reason")
        items = projects[pid][field]
        i = next((i for i, it in enumerate(items) if not it.get("done") and str(it.get(key, "")).strip() == text), None)
        if not text or i is None:
            raise ActionError("unknownItem")
        save(data_dir, projects, pid, **{field: [*items[:i], {**items[i], "done": True}, *items[i + 1:]]})
        record(data_dir, pid, event_type, reason, text=text)
    return act


def decision(data_dir, action):
    """记一条决定：{"type": "decision", "project": id, "text": 决定, "reason": 可选}。只追加事件，项目不变。"""
    _, pid, text, reason = target(data_dir, action, "text", "reason")
    if not text:
        raise ActionError("emptyText")
    record(data_dir, pid, "decision", reason, text=text)


def is_int(v, low, high):
    return type(v) is int and low <= v <= high  # type() 而不是 isinstance：true/false 不算数字


def str_list(v):
    """去掉首尾空白和空行的字符串列表；不是字符串列表就拒绝。"""
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ActionError("badRequest")
    return [x.strip() for x in v if x.strip()]


LANGUAGES = ("", "en", "zh-CN", "zh-TW")  # "" = 跟随浏览器


def settings(data_dir, action):
    """改设置：{"type": "settings", 要改的键: 新值, ...}，只能改页面上那六项，没给的键不变。
    返回改了扫描的文件夹或账号没有：改了就要重新扫描。"""
    old = collect.load_data(data_dir)[0]
    changes = {k: v for k, v in action.items() if k != "type"}
    if not set(changes) <= {"boardName", "language", "activeLimit", "stalledDays", "roots", "owners"}:
        raise ActionError("badRequest")
    if not isinstance(changes.get("boardName", ""), str) or changes.get("language", "") not in LANGUAGES:
        raise ActionError("badRequest")
    if "boardName" in changes:
        changes["boardName"] = changes["boardName"].strip()
    if "activeLimit" in changes and not is_int(changes["activeLimit"], 1, float("inf")):
        raise ActionError("badLimit")
    if "stalledDays" in changes and not is_int(changes["stalledDays"], 1, 36500):  # 上限同 load_data
        raise ActionError("badDays")
    for key in ("roots", "owners"):
        if key in changes:
            changes[key] = str_list(changes[key])
    for root in changes.get("roots", []):
        if not pathlib.Path(root).expanduser().is_dir():
            raise ActionError("badFolder", root)
    collect.write_json(data_dir / collect.SETTINGS, {**old, **changes})
    return any(k in changes and changes[k] != old[k] for k in ("roots", "owners"))


ACTIONS = {
    "settings": settings, "statusChange": status_change, "setNextStep": set_next_step, "nextStepDone": next_step_done, "decision": decision,
    "todoDone": check_off("todos", "text", "todoDone"), "milestoneDone": check_off("milestones", "name", "milestoneDone"),
}
LOCK = threading.Lock()  # 同一个服务里的写入一个一个来；和 Claude 同时写时按“后写的覆盖先写的”


class Handler(BaseHTTPRequestHandler):
    def send(self, code, body, ctype="application/json; charset=utf-8"):
        raw = (json.dumps(body, ensure_ascii=False) if ctype.startswith("application/json") else body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def foreign(self):
        """Host 不是本机地址的请求（DNS 重绑定）一律拒绝，回 403。"""
        port = self.server.server_address[1]
        if self.headers.get("Host") in (f"{HOST}:{port}", f"localhost:{port}"):
            return False
        self.send(403, {"error": "forbidden"})
        return True

    def do_GET(self):
        if self.foreign():
            return
        if self.path not in ("/api/state", "/"):
            return self.send(404, {"error": "notFound"})
        try:
            state = self.server.state(rescan=True)
        except Exception as e:  # 数据文件坏了（比如手改出错）：和 do_POST 一样告诉页面，服务继续跑
            self.log_error("读取数据失败：%r", e)
            if self.path == "/api/state":
                return self.send(500, {"error": "dataError", "detail": str(e)})
            return self.send(500, f"数据文件读不了 / Data file unreadable:\n{e}\n", "text/plain; charset=utf-8")
        if self.path == "/api/state":
            self.send(200, state)
        else:
            self.send(200, collect.render({**state, "served": True}), "text/html; charset=utf-8")  # served：页面据此打开编辑功能

    def do_POST(self):
        if self.foreign():
            return
        if self.path != "/api/action":
            return self.send(404, {"error": "notFound"})
        # 只收 JSON：别的网站跨域发 JSON 要先过预检，本服务不答应预检，浏览器就不会发出去
        if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
            return self.send(415, {"error": "badRequest"})
        try:
            action = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        except ValueError:  # 请求体不是 JSON（UnicodeDecodeError 也是 ValueError）
            return self.send(400, {"error": "badRequest"})
        try:
            if not isinstance(action, dict) or action.get("type") not in ACTIONS:
                raise ActionError("badRequest")
            with LOCK:
                rescan = ACTIONS[action["type"]](self.server.data_dir, action)  # 只有改设置时可能返回 True
                state = self.server.state(rescan=bool(rescan))
                collect.write_atomic(self.server.data_dir / "index.html", collect.render(state))  # 双击打开的静态网页也是最新的
        except ActionError as e:
            return self.send(400, {"error": e.args[0], **({"detail": e.args[1]} if len(e.args) > 1 else {})})
        except Exception as e:  # 数据文件坏了、磁盘写不进去：告诉页面，服务继续跑
            self.log_error("%s 失败：%r", action.get("type"), e)
            return self.send(500, {"error": "dataError", "detail": str(e)})
        self.send(200, {"state": state})


class Server(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"  # Windows 上 SO_REUSEADDR 会让两个进程绑同一个端口，端口被占时就该报错
    repos = None  # 上次扫描仓库的结果

    def state(self, rescan):
        """完整状态。rescan=False 时用上次的扫描结果（还没扫过就扫一次）；改扫描的文件夹或账号的操作要传 True。"""
        if rescan or self.repos is None:
            self.repos = collect.scan_roots(collect.load_data(self.data_dir)[0]["roots"])
        return collect.load_state(self.data_dir, self.imported, self.repos)


def make_server(data_dir, port=PORT, imported=False):
    """建好服务但不启动；port=0 时由系统挑一个空闲端口，实际端口看 server.server_address[1]。"""
    server = Server((HOST, port), Handler)
    server.data_dir, server.imported = pathlib.Path(data_dir), imported
    return server


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=collect.DATA_DIR, help=f"数据文件夹，默认 {collect.DATA_DIR}")
    ap.add_argument("--port", type=int, default=PORT, help=f"端口，默认 {PORT}")
    args = ap.parse_args()
    data_dir = pathlib.Path(args.data).expanduser()
    legacy = collect.HERE / "notes.json"
    imported = collect.init_data(data_dir, legacy)
    if imported:
        print(f"已把旧的 {legacy} 导入到 {data_dir}，原文件保留，之后不再读取它。")
    try:
        server = make_server(data_dir, args.port, imported)
    except OSError as e:
        raise SystemExit(f"端口 {args.port} 用不了（{e}），换一个：python3 serve.py --port <端口>")
    url = f"http://{HOST}:{server.server_address[1]}/"
    print(f"看板：{url}　数据：{data_dir}　按 Ctrl+C 停止")
    webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
