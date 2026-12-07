#!/usr/bin/env python3
"""本地服务：只监听 127.0.0.1，提供看板页面，并把页面上的编辑写回数据文件夹（见 docs/adr/0002）。

用法：
  python3 serve.py                 用 ~/.project-panorama/，启动后打开浏览器
  python3 serve.py --data <路径>    换一个数据文件夹
  python3 serve.py --port <端口>    换一个端口，默认 8765

接口（每次请求都重新读数据文件、重新扫描仓库，所以 Claude 直接改文件也能马上看到）：
  GET  /            看板页面，可以编辑
  GET  /api/state   完整状态：设置、项目、事件、扫描结果，和静态网页里的数据一样
  POST /api/action  执行一个操作，请求体是 JSON；成功返回 {"state": 完整状态}，失败返回 400 和 {"error": 错误代码}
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
    """操作不合法。args[0] 是错误代码，页面按 strings.json 里的 error.<代码> 显示。"""


def status_change(data_dir, action):
    """改状态：{"type": "statusChange", "project": id, "status": 五种之一, "reason": 可选}。状态没变时什么也不写。"""
    _, projects, _ = collect.load_data(data_dir)
    pid, to, reason = action.get("project"), action.get("status"), action.get("reason", "")
    if not isinstance(pid, str) or pid not in projects:
        raise ActionError("unknownProject")
    if to not in collect.STATUSES:
        raise ActionError("badStatus")
    if not isinstance(reason, str):
        raise ActionError("badRequest")
    old = projects[pid]["status"]
    if to == old:
        return
    collect.write_json(data_dir / collect.PROJECTS, {**projects, pid: {**projects[pid], "status": to}})
    event = {"project": pid, "at": collect.datetime.datetime.now().isoformat(timespec="seconds"), "by": "you",
             "type": "statusChange", "from": old, "to": to}
    collect.append_event(data_dir, {**event, "reason": reason.strip()} if reason.strip() else event)


ACTIONS = {"statusChange": status_change}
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
            state = collect.load_state(self.server.data_dir, self.server.imported)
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
                ACTIONS[action["type"]](self.server.data_dir, action)
                state = collect.load_state(self.server.data_dir, self.server.imported)
                collect.write_atomic(self.server.data_dir / "index.html", collect.render(state))  # 双击打开的静态网页也是最新的
        except ActionError as e:
            return self.send(400, {"error": e.args[0]})
        except Exception as e:  # 数据文件坏了、磁盘写不进去：告诉页面，服务继续跑
            self.log_error("%s 失败：%r", action.get("type"), e)
            return self.send(500, {"error": "dataError", "detail": str(e)})
        self.send(200, {"state": state})


class Server(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"  # Windows 上 SO_REUSEADDR 会让两个进程绑同一个端口，端口被占时就该报错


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
