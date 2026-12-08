#!/usr/bin/env python3
"""本地服务：只监听 127.0.0.1，提供看板页面，并把页面上的编辑写回数据文件夹（见 docs/adr/0002）。

用法：
  python3 serve.py                 用 ~/.project-panorama/，启动后打开浏览器
  python3 serve.py --data <路径>    换一个数据文件夹
  python3 serve.py --port <端口>    换一个端口，默认 8765
  python3 serve.py --update-url <地址>  检查更新时读的地址（测试用），也可以用环境变量 PANORAMA_UPDATE_URL

接口（每次请求都重新读数据文件，所以 agent 直接改文件也能马上看到）：
  GET  /            看板页面，可以编辑；用上次的扫描结果马上回（数据里带 stale），页面随后自己请求 /api/state 拿新的
  GET  /api/state   完整状态：设置、项目、事件、扫描结果，和静态网页里的数据一样；重新扫描仓库
  POST /api/action  执行一个操作，请求体是 JSON；成功返回 {"state": 完整状态}，失败返回 400 和 {"error": 错误代码}（去掉的 setNextStep、nextStepDone 是 nextStepRemoved）；请求体超过 1 MB 返回 413
                    操作有：settings、statusChange、decision、todoDone、milestoneDone、todoAdd、todoMove、todoBlocking、projectOrder，格式见各自的函数
                    扫描结果用上次的：操作只改项目和事件，不用每点一下都等几秒扫描；改了扫描的文件夹或账号时才重新扫描
  POST /api/check-updates  检查更新，请求体 {"auto": 可选布尔}；返回和 /api/action 一样。联网失败也是 200，结果里 ok 为 false
"""
import argparse
import datetime
import json
import os
import pathlib
import sys
import threading
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import collect

HOST = "127.0.0.1"
PORT = 8765
UPDATE_URL = "https://api.github.com/repos/sunnclaw/project-panorama/releases/latest"
UPDATE_URL_ENV = "PANORAMA_UPDATE_URL"
UPDATE_TIMEOUT = 5  # 秒；断网时页面上的“检查中”不要等太久
MAX_BODY = 1 << 20  # 请求体上限 1 MB；页面发的操作只有几百字节


class ActionError(Exception):
    """操作不合法。args[0] 是错误代码，页面按 strings.json 里的 error.<代码> 显示；args[1] 可选，是附带的说明（比如不存在的文件夹）。"""


def read_project_action(data_dir, action, *fields):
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
    collect.save_projects(data_dir, {**projects, pid: {**projects[pid], **changes}})


def record(data_dir, pid, event_type, reason="", **content):
    """追加一条记录人是“你”的事件；原因为空就不写这个键。"""
    event = {"project": pid, "at": datetime.datetime.now().isoformat(timespec="seconds"), "by": "you", "type": event_type, **content}
    collect.append_event(data_dir, {**event, "reason": reason} if reason else event)


def status_change(data_dir, action):
    """改状态：{"type": "statusChange", "project": id, "status": 五种之一, "reason": 可选}。状态没变时什么也不写。"""
    projects, pid, reason = read_project_action(data_dir, action, "reason")
    to = action.get("status")
    if to not in collect.STATUSES:
        raise ActionError("badStatus")
    old = projects[pid]["status"]
    if to == old:
        return
    if to == "active":  # 改回进行中的排在进行中的最后，不回到暂停前的位置
        settings = collect.load_data(data_dir)[0]
        collect.save_settings(data_dir, {**settings, "activeOrder": [x for x in collect.active_order(settings, projects) if x != pid] + [pid]})
    save(data_dir, projects, pid, status=to)
    record(data_dir, pid, "statusChange", reason, **{"from": old, "to": to})


def check_off(field, key, event_type):
    """勾掉一项：{"type": ..., "project": id, "text": 这一项的文字, "reason": 可选}。
    按文字认第一个没完成的那项（collect.find_open）。"""
    def act(data_dir, action):
        projects, pid, text, reason = read_project_action(data_dir, action, "text", "reason")
        items = projects[pid][field]
        i = collect.find_open(items, text, key)
        if i is None:
            raise ActionError("unknownItem")
        save(data_dir, projects, pid, **{field: [*items[:i], {**items[i], "done": True}, *items[i + 1:]]})
        record(data_dir, pid, event_type, reason, text=text)
    return act


def is_blocking(action, default):
    blocking = action.get("blocking", default)
    if not isinstance(blocking, bool):
        raise ActionError("badRequest")
    return blocking


def todo_add(data_dir, action):
    """新增待办，排在最后：{"type": "todoAdd", "project": id, "text": 文字, "who": "you" | "agent" | "external", "blocking": 可选布尔}。
    文字不能为空，也不能和这个项目里没完成的待办相同。不产生事件。"""
    projects, pid, text = read_project_action(data_dir, action, "text")
    todos, blocking = projects[pid]["todos"], is_blocking(action, False)
    if action.get("who") not in collect.WHO_WRITTEN:  # 不收旧写法 "claude"
        raise ActionError("badWho")
    if not text:
        raise ActionError("emptyText")
    if collect.find_open(todos, text) is not None:
        raise ActionError("duplicateTodo")
    save(data_dir, projects, pid, todos=[*todos, {"text": text, "who": action["who"], "done": False, **({"blocking": True} if blocking else {})}])


def todo_move(data_dir, action):
    """调整待办的顺序：{"type": "todoMove", "project": id, "text": 要移的那条, "before": 移到这一条之前；不写就移到最后}。不产生事件。"""
    projects, pid, text, before = read_project_action(data_dir, action, "text", "before")
    todos = list(projects[pid]["todos"])
    i = collect.find_open(todos, text)
    if i is None or before and (before == text or collect.find_open(todos, before) is None):
        raise ActionError("unknownItem")
    moved = todos.pop(i)
    todos.insert(collect.find_open(todos, before) if before else len(todos), moved)
    save(data_dir, projects, pid, todos=todos)


def todo_blocking(data_dir, action):
    """设置一条待办是否挡路：{"type": "todoBlocking", "project": id, "text": 文字, "blocking": 布尔}。不产生事件。"""
    projects, pid, text = read_project_action(data_dir, action, "text")
    todos, blocking = projects[pid]["todos"], is_blocking(action, None)
    i = collect.find_open(todos, text)
    if i is None:
        raise ActionError("unknownItem")
    save(data_dir, projects, pid, todos=[*todos[:i], {**todos[i], "blocking": blocking}, *todos[i + 1:]])


def project_order(data_dir, action):
    """设置进行中项目的先后：{"type": "projectOrder", "order": [项目 id, ...]}，排第一的是焦点。只接受现有项目的 id；
    存下来的只有进行中的项目，重复的留第一次出现的。不产生事件。"""
    settings, projects, _ = collect.load_data(data_dir)
    order = action.get("order")
    if not collect.is_str_list(order):
        raise ActionError("badRequest")
    if not set(order) <= set(projects):
        raise ActionError("unknownProject")
    active = [pid for pid in dict.fromkeys(order) if projects[pid]["status"] == "active"]
    collect.save_settings(data_dir, {**settings, "activeOrder": active})


def decision(data_dir, action):
    """记一条决定：{"type": "decision", "project": id, "text": 决定, "reason": 可选}。只追加事件，项目不变。"""
    _, pid, text, reason = read_project_action(data_dir, action, "text", "reason")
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


EDITABLE = set(collect.DEFAULT_SETTINGS) - {"lastUpdateCheck", "activeOrder"}  # 上次检查更新的结果只由 check_updates 写，项目先后只由 project_order 写
CLEAN = {"boardName": str.strip, "roots": str_list, "owners": str_list}  # 保存前整理；boardName 的类型先查过


def settings(data_dir, action):
    """改设置：{"type": "settings", 要改的键: 新值, ...}，只能改 EDITABLE 里的键，没给的键不变。
    返回改了扫描的文件夹或账号没有：改了就要重新扫描。"""
    old = collect.load_data(data_dir)[0]
    given = {k: v for k, v in action.items() if k != "type"}
    if not set(given) <= EDITABLE:
        raise ActionError("badRequest")
    if not isinstance(given.get("boardName", ""), str) or given.get("language", "") not in ("", *collect.LANGUAGES):  # "" = 跟随浏览器
        raise ActionError("badRequest")
    if not isinstance(given.get("autoCheckUpdates", True), bool):
        raise ActionError("badRequest")
    if "activeLimit" in given and not is_int(given["activeLimit"], 1, float("inf")):
        raise ActionError("badLimit")
    if "stalledDays" in given and not is_int(given["stalledDays"], 1, collect.MAX_STALLED_DAYS):
        raise ActionError("badDays")
    changes = {k: CLEAN.get(k, lambda v: v)(v) for k, v in given.items()}
    for root in changes.get("roots", []):
        if not pathlib.Path(root).expanduser().is_dir():
            raise ActionError("badFolder", root)
    collect.save_settings(data_dir, {**old, **changes})
    return any(k in changes and changes[k] != old[k] for k in ("roots", "owners"))


def fetch_latest(url):
    """读最新 Release，只取版本号、说明和 zip 链接。请求只是一个 GET，请求头只有固定的 User-Agent 和 Accept，不带任何本机信息。"""
    req = urllib.request.Request(url, headers={"User-Agent": "project-panorama", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=UPDATE_TIMEOUT) as r:
        release = json.loads(r.read())
    tag, notes = release["tag_name"], release.get("body") or ""
    if not isinstance(tag, str) or not isinstance(notes, str):
        raise ValueError(f"Release 格式不对：{release!r:.200}")
    return {"latest": ".".join(map(str, collect.version_tuple(tag))), "notes": notes, "zip": collect.https_or_none(release.get("zipball_url"))}


def check_updates(data_dir, url, action):
    """检查更新：{"auto": 可选布尔}。auto 时关了自动检查、或者今天已经查过，就不联网，返回 None；
    否则联网，返回要存进设置的结果，失败也返回（记下时间，免得断网时每次打开页面都再试）。"""
    auto = action.get("auto", False)
    if not isinstance(auto, bool):
        raise ActionError("badRequest")
    current = collect.load_data(data_dir)[0]
    now = datetime.datetime.now()
    last = current["lastUpdateCheck"]
    if auto and (not current["autoCheckUpdates"] or isinstance(last, dict) and str(last.get("at", ""))[:10] == now.date().isoformat()):
        return None
    try:
        result = {"ok": True, **fetch_latest(url)}
    except Exception as e:  # 断网、超时、返回的不是 Release：页面只显示一句提示
        print(f"检查更新失败（{url}）：{e!r}", file=sys.stderr)
        result = {"ok": False}
    return {"at": now.isoformat(timespec="seconds"), **result}


def save_check(data_dir, result):
    if result:
        collect.save_settings(data_dir, {**collect.load_data(data_dir)[0], "lastUpdateCheck": result})


ACTIONS = {
    "settings": settings, "statusChange": status_change, "decision": decision,
    "todoAdd": todo_add, "todoMove": todo_move, "todoBlocking": todo_blocking, "projectOrder": project_order,
    "todoDone": check_off("todos", "text", "todoDone"), "milestoneDone": check_off("milestones", "name", "milestoneDone"),
}
REMOVED = ("setNextStep", "nextStepDone")  # v0.4 去掉的操作：旧页面或旧脚本发来时说清楚原因
LOCK = threading.Lock()  # 同一个服务里的读写一个一个来（读也可能写回：旧格式转换）；和 agent 同时写时按“后写的覆盖先写的”


class Handler(BaseHTTPRequestHandler):
    def send(self, code, body, ctype="application/json; charset=utf-8"):
        raw = (json.dumps(body, ensure_ascii=False) if ctype.startswith("application/json") else body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def refuse_foreign_host(self):
        """Host 不是本机地址的请求（DNS 重绑定）一律拒绝，回 403。"""
        port = self.server.server_address[1]
        if self.headers.get("Host") in (f"{HOST}:{port}", f"localhost:{port}"):
            return False
        self.send(403, {"error": "forbidden"})
        return True

    def route(self):
        return urllib.parse.urlsplit(self.path).path  # 查询参数不影响路由：/?x=1 就是 /

    def do_GET(self):
        if self.refuse_foreign_host():
            return
        path = self.route()
        if path not in ("/api/state", "/"):
            return self.send(404, {"error": "notFound"})
        try:
            # 页面用上次的扫描结果马上回，不等扫描（约半秒）；页面看到 stale 会自己再请求 /api/state，那一次才重新扫描。
            # 换语言后的重新加载带 ?cached：两边都不用再扫
            cached = urllib.parse.urlsplit(self.path).query == "cached"
            with LOCK:
                stale = path == "/" and not cached and self.server.repos is not None
                state = self.server.state(rescan=path == "/api/state" and not cached)
        except Exception as e:  # 数据文件坏了（比如手改出错）：和 do_POST 一样告诉页面，服务继续跑
            self.log_error("读取数据失败：%r", e)
            if path == "/api/state":
                return self.send(500, {"error": "dataError", "detail": str(e)})
            return self.send(500, f"数据文件读不了 / Data file unreadable:\n{e}\n", "text/plain; charset=utf-8")
        if path == "/api/state":
            self.send(200, state)
        else:
            self.send(200, collect.render({**state, "served": True, "stale": stale}), "text/html; charset=utf-8")  # served：页面据此打开编辑功能

    def do_POST(self):
        if self.refuse_foreign_host():
            return
        path = self.route()
        if path not in ("/api/action", "/api/check-updates"):
            return self.send(404, {"error": "notFound"})
        # 只收 JSON：别的网站跨域发 JSON 要先过预检，本服务不答应预检，浏览器就不会发出去
        if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
            return self.send(415, {"error": "badRequest"})
        length = self.headers.get("Content-Length", "")
        if not length.isdecimal():  # 缺失或负数：rfile.read(-1) 会一直读到连接关闭
            return self.send(400, {"error": "badRequest"})
        if int(length) > MAX_BODY:
            return self.send(413, {"error": "tooLarge"})
        try:
            action = json.loads(self.rfile.read(int(length)))
        except ValueError:  # 请求体不是 JSON（UnicodeDecodeError 也是 ValueError）
            return self.send(400, {"error": "badRequest"})
        try:
            if not isinstance(action, dict):
                raise ActionError("badRequest")
            if path == "/api/check-updates":
                result = check_updates(self.server.data_dir, self.server.update_url, action)  # 联网可能要几秒，不占着写入锁
                run = lambda data_dir, _: save_check(data_dir, result)
            elif action.get("type") in ACTIONS:
                run = ACTIONS[action["type"]]
            elif action.get("type") in REMOVED:
                raise ActionError("nextStepRemoved")
            else:
                raise ActionError("badRequest")
            with LOCK:
                rescan = run(self.server.data_dir, action)  # 只有改设置时可能返回 True
                state = self.server.state(rescan=bool(rescan))
                collect.save_page(self.server.data_dir, state)  # 双击打开的静态网页也是最新的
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
        state = collect.load_state(self.data_dir, self.imported, self.repos)
        self.imported = False  # “已导入”只在启动后的第一份状态（第一次打开的页面）里提示
        return state


def make_server(data_dir, port=PORT, imported=False, update_url=None):
    """建好服务但不启动；port=0 时由系统挑一个空闲端口，实际端口看 server.server_address[1]。
    检查更新的地址：参数 > 环境变量 PANORAMA_UPDATE_URL > GitHub 上这个仓库的最新 Release。"""
    server = Server((HOST, port), Handler)
    server.data_dir, server.imported = pathlib.Path(data_dir), imported
    server.update_url = update_url or os.environ.get(UPDATE_URL_ENV) or UPDATE_URL
    return server


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=collect.DATA_DIR, help=f"数据文件夹，默认 {collect.DATA_DIR}")
    ap.add_argument("--port", type=int, default=PORT, help=f"端口，默认 {PORT}")
    ap.add_argument("--update-url", help=f"检查更新时读的地址，默认 {UPDATE_URL}；也可以用环境变量 {UPDATE_URL_ENV}")
    args = ap.parse_args()
    data_dir = pathlib.Path(args.data).expanduser()
    legacy = collect.HERE / "notes.json"
    imported = collect.init_data(data_dir, legacy)
    if imported:
        print(f"已把旧的 {legacy} 导入到 {data_dir}，原文件保留，之后不再读取它。")
    try:
        server = make_server(data_dir, args.port, imported, args.update_url)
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
