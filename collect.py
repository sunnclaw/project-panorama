#!/usr/bin/env python3
"""扫描本机 git 仓库，加上数据文件夹里的设置、项目和事件，把 template.html 填成看板 index.html。

用法：
  python3 collect.py               读 ~/.project-panorama/，在里面生成 index.html
  python3 collect.py --data <路径>  换一个数据文件夹
  python3 collect.py --repos       只扫描，把仓库按 worktree 组输出成 JSON（agent 首次梳理用）
  python3 collect.py --demo        用 demo.json 里编好的项目、事件和仓库生成 demo.html，不碰你的数据和仓库
第一次运行时会建好数据文件夹；代码文件夹里有旧的 notes.json 时导入一次，原文件保留。
"""
import argparse
import datetime
import itertools
import json
import os
import pathlib
import random
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

HERE = pathlib.Path(__file__).parent
VERSION = "0.5.0"  # 语义化版本；发版时和 changelog.json 最上面那条一起改，再打 tag v<版本号>
DAYS = 30
DEPTH = 2  # roots 下面往里找几层仓库
SKIP_DIRS = {"node_modules", "venv", "__pycache__"}
SCAN_WORKERS = 16  # 同时扫描的仓库数；线程只是等 git 子进程，不占 CPU


# ---------- 数据文件夹（默认 ~/.project-panorama/，--data 可换；见 docs/adr/0001） ----------
# 这几份文件的格式是对 agent 公开的契约（docs/agent-guide.md、docs/daily-briefing-prompt.md），改格式要同步改这两份说明。
#
# settings.json  设置，缺的键用 DEFAULT_SETTINGS 补：
#   boardName         看板名称，"" = 用当前语言的默认名
#   language          "" = 跟随浏览器；或 "en" / "zh-CN" / "zh-TW"
#   activeLimit       进行中上限（整数）
#   stalledDays       停滞天数（整数）
#   roots             要扫描的文件夹，可以用 ~；第一次运行时为空，页面直接打开设置页让用户先填
#   owners            我的账号（GitHub 用户名），origin 不属于这些账号的仓库算别人的
#   activeOrder       进行中项目的先后，项目 id 的列表，由用户在页面上排，排第一的是焦点；agent 不改它。
#                     不在列表里的进行中项目排在后面，按 projects.json 里的顺序；列表里不是进行中的 id 忽略
#   autoCheckUpdates  是否自动检查更新
#   lastUpdateCheck   上次检查更新的时间和结果，null = 还没检查过；由 serve.py 写：
#                     {"at": ISO 本地时间, "ok": true, "latest": "0.3.0", "notes": Release 说明, "zip": 下载链接或 null}
#                     检查失败时是 {"at": ..., "ok": false}
#
# projects.json  { "<项目 id>": 项目 }，id 是稳定的键，不随名称改变：
#   title       名称
#   tagline     一句话简介
#   status      "idea" | "active" | "paused" | "done" | "dropped"
#   paths       关联的路径列表（仓库或普通文件夹），可以用 ~
#   milestones  [{ "name": "...", "done": false }]，第一个没完成的就是当前阶段
#   todos       [{ "text": "...", "who": "you" | "agent" | "external", "done": false, "blocking": true }]，有顺序：
#               列表里的先后就是待办的先后，第一条没完成、且不是外部办的就是下一步（见 docs/adr/0004）。
#               "external" 是要等别人的事；blocking 可以不写，也可以写 true / false / null，只有 true 表示挡路：
#               没完成的挡路待办就是卡点（见 docs/adr/0005）。
#               旧数据里的 "claude" 仍然接受，等同 "agent"
#
# events.jsonl  事件，一行一个 JSON 对象，只追加、不修改：
#   project  项目 id
#   at       时间，ISO 8601 本地时间，如 "2026-12-07T09:30:00"
#   by       记录人："you" | "agent"；也可以写 agent 自己的名字，页面照原样显示
#   type     "statusChange" | "decision" | "milestoneDone" | "todoDone"；旧数据里还有 "nextStepDone"，照常显示，不再产生新的
#            项目本身的变动（docs/adr/0006）："projectCreated" | "projectRenamed" | "projectDeleted" | "pathLinked" | "pathUnlinked"
#            | "milestoneAdded" | "milestoneRenamed" | "milestoneRemoved"；删掉的项目的事件留着，页面上不再显示
#   from/to  statusChange、projectRenamed、milestoneRenamed 有：原来的和新的（状态或名称）
#   text     其余类型的内容：决定、项目名称、路径、里程碑名或待办的文字
#   reason   可选，原因
#
# briefings/YYYY-MM-DD.md  每日梳理写的简报（可选），最新一份显示在总览上
DATA_DIR = "~/.project-panorama"
SETTINGS, PROJECTS, EVENTS, PAGE = "settings.json", "projects.json", "events.jsonl", "index.html"
STATUSES = ("idea", "active", "paused", "done", "dropped")
WHO_WRITTEN = ("you", "agent", "external")  # 页面和 agent 现在写的
WHO = (*WHO_WRITTEN, "claude")  # 读的时候还接受 "claude"：v0.2.2 及之前的写法
MAX_STALLED_DAYS = 36500  # 再大 today - timedelta 会越过公元 1 年，derive() 崩；页面从数据里的 maxStalledDays 读
LANGUAGES = tuple(json.loads((HERE / "strings.json").read_text(encoding="utf-8")))  # 文案表里有的语言就是支持的语言
DEFAULT_SETTINGS = {
    "boardName": "", "language": "", "activeLimit": 3, "stalledDays": 14,
    "roots": [], "owners": [], "activeOrder": [], "autoCheckUpdates": True, "lastUpdateCheck": None,
}
DEFAULT_PROJECT = {"tagline": "", "status": "idea", "paths": [], "milestones": [], "todos": []}


def write_atomic(path, text):
    """先写临时文件再改名，中途断掉也不会留下写了一半的文件。"""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")  # 每次一个新名字，同时写的进程不共用临时文件
    try:
        with open(fd, "w", encoding="utf-8", newline="\n") as f:  # 各系统都用 \n，文件一样
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def write_json(path, obj):
    write_atomic(path, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def save_settings(data_dir, settings):
    write_json(data_dir / SETTINGS, settings)


def save_projects(data_dir, projects):
    write_json(data_dir / PROJECTS, projects)


def save_page(data_dir, data):
    """双击打开的静态网页。"""
    write_atomic(data_dir / PAGE, render(data))


def append_event(data_dir, event):
    """在 events.jsonl 末尾追加一行。手写追加的最后一行没换行时先补一个，免得两条粘成一行。"""
    path = data_dir / EVENTS
    with open(path, "a+b") as f:
        f.seek(0, os.SEEK_END)
        if f.tell():
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                f.write(b"\n")
        f.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))


def init_data(data_dir, legacy_notes):
    """数据文件夹不存在就用默认设置建好。还没有 projects.json 时，如果有旧的 notes.json 就导入一次。返回是否导入了。"""
    data_dir.mkdir(parents=True, exist_ok=True)
    if not (data_dir / SETTINGS).exists():
        write_json(data_dir / SETTINGS, DEFAULT_SETTINGS)
    (data_dir / EVENTS).touch()
    if (data_dir / PROJECTS).exists():
        return False
    if not legacy_notes.exists():
        write_json(data_dir / PROJECTS, {})
        return False
    notes = json.loads(legacy_notes.read_text(encoding="utf-8"))
    repos = collect([pathlib.Path(r).expanduser() for r in notes.get("roots", [])])
    settings, projects = import_notes(notes, repos)
    old = json.loads((data_dir / SETTINGS).read_text(encoding="utf-8"))
    write_json(data_dir / SETTINGS, {**old, **settings})
    write_json(data_dir / PROJECTS, projects)  # 最后写：它在了就代表导入完成，下次不再导入
    return True


def import_notes(notes, repos):
    """把 v0.1 的 notes.json 换成 (要改的设置, 项目)。丢掉 stage、focus、updated；扫描到的同名仓库作为关联路径；卡点变成挡路的待办。"""
    settings = {k: notes[k] for k in ("roots", "owners") if k in notes}
    projects = {}
    for pid, p in notes.get("projects", {}).items():
        projects[pid] = migrate_project(pid, {
            "title": p.get("title", pid),
            "tagline": p.get("tagline", ""),
            "status": p.get("status") if p.get("status") in STATUSES else "idea",
            "paths": [r["path"] for r in repos if r["name"] == pid],
            # 规整成 load_data 要的形状：v0.1 页面只看真假，缺 done 或 text 不是字符串也能用
            "milestones": [{"name": str(m.get("name", "")), "done": bool(m.get("done"))} for m in p.get("milestones", [])],
            "todos": [{"text": str(t.get("text", "")), "who": "you" if t.get("who") in ("你", "you") else "agent", "done": bool(t.get("done"))}
                      for t in p.get("todos", [])],
            "blockers": [str(b) for b in p.get("blockers", [])],
        })
    return settings, projects


def https_or_none(v):
    return v if isinstance(v, str) and v.startswith("https://") else None  # 页面会把它做成链接，别的协议（javascript: 等）不收


def is_str_list(v):
    return isinstance(v, list) and all(isinstance(x, str) for x in v)


def is_list_of(v, shape):
    """v 是对象列表，每个对象的 shape 里的键都通过对应的检查（缺的键按 None 检查）。"""
    return isinstance(v, list) and all(isinstance(x, dict) and all(ok(x.get(k)) for k, ok in shape.items()) for x in v)


MILESTONE = {"name": lambda v: isinstance(v, str), "done": lambda v: isinstance(v, bool)}
TODO = {"text": lambda v: isinstance(v, str), "who": lambda v: v in WHO, "done": lambda v: isinstance(v, bool),
        "blocking": lambda v: v is None or isinstance(v, bool)}


def read_settings(raw):
    """校验 settings.json 的内容，补上缺的键；上次检查更新的下载链接不是 https 就换成 None。"""
    if not isinstance(raw, dict):  # 手改成了列表或一句话：说清楚哪里不对，而不是报一个 TypeError
        raise ValueError(f"{SETTINGS}：内容是 {raw!r:.80}，必须是一个 {{...}} 对象")
    settings = {**DEFAULT_SETTINGS, **raw}
    for key in ("activeLimit", "stalledDays"):
        if type(settings[key]) is not int or settings[key] < 0:  # type() 而不是 isinstance：true/false 不算数字
            raise ValueError(f"{SETTINGS}：{key} 是 {settings[key]!r}，必须是不小于 0 的整数")
    if settings["stalledDays"] > MAX_STALLED_DAYS:
        raise ValueError(f"{SETTINGS}：stalledDays 是 {settings['stalledDays']!r}，不能超过 {MAX_STALLED_DAYS}（100 年）")
    for key in ("roots", "owners", "activeOrder"):
        if not is_str_list(settings[key]):
            raise ValueError(f"{SETTINGS}：{key} 是 {settings[key]!r}，必须是字符串的列表，没有就写 []")
    check = settings["lastUpdateCheck"]
    if isinstance(check, dict) and "zip" in check:
        return {**settings, "lastUpdateCheck": {**check, "zip": https_or_none(check["zip"])}}
    return settings


def read_project(pid, raw):
    """校验 projects.json 里的一个项目，补上缺的字段。"""
    if not isinstance(raw, dict):
        raise ValueError(f"{PROJECTS}：项目 {pid} 是 {raw!r:.80}，必须是一个 {{...}} 对象")
    p = {"title": pid, **DEFAULT_PROJECT, **raw}
    rules = [
        ("status", p["status"] in STATUSES, f"只能是 {' / '.join(STATUSES)}"),
        ("paths", is_str_list(p["paths"]), "必须是路径字符串的列表，如 [\"D:/Dev/x\"]"),
        ("milestones", is_list_of(p["milestones"], MILESTONE), "必须是 [{\"name\": \"...\", \"done\": false}] 这样的列表"),
        ("todos", is_list_of(p["todos"], TODO), "必须是 [{\"text\": \"...\", \"who\": \"you\"、\"agent\" 或 \"external\", \"done\": false}] 这样的列表，blocking 不写或写 true / false"),
    ]
    for key, ok, rule in rules:
        if not ok:
            raise ValueError(f"{PROJECTS}：项目 {pid} 的 {key} 是 {p[key]!r}，{rule}")
    return p


def find_open(items, text, key="text"):
    """第一条没完成、去掉首尾空白后文字（key 这个字段）是 text 的条目的序号；text 为空或找不到返回 None。
    待办和里程碑都按文字认，不按序号：agent 同时增删了条目，序号会错位。"""
    return next((i for i, it in enumerate(items) if not it["done"] and it[key].strip() == text), None) if text else None


def migrate_project(pid, p):
    """v0.3 及之前的项目换成新格式。p 的 todos 要已经是合法的形状：来自 read_project，或者 import_notes 规整过的（它不经过 read_project）。
    文字相同只和没完成的待办比。
    nextStep 有内容就变成排第一的待办（由你办）；和某条待办文字完全相同时不重复添加，只把那一条挪到最前。
    blockers 里每条变成挡路的待办（由你办），排在原有待办之后；文字完全相同时只给那一条加上挡路标记。"""
    if "nextStep" not in p and "blockers" not in p:
        return p
    step, blockers = p.get("nextStep") or "", p.get("blockers") or []  # 手改写成 null：当作没有
    if not isinstance(step, str):
        raise ValueError(f"{PROJECTS}：项目 {pid} 的 nextStep 是 {step!r}，必须是字符串（这个字段已经取消，删掉它也行）")
    if not is_str_list(blockers):
        raise ValueError(f"{PROJECTS}：项目 {pid} 的 blockers 是 {blockers!r}，必须是字符串的列表（这个字段已经取消，删掉它也行）")
    todos = list(p["todos"])
    if step.strip():
        i = find_open(todos, step.strip())
        todos.insert(0, {"text": step.strip(), "who": "you", "done": False} if i is None else todos.pop(i))
    for text in filter(None, (b.strip() for b in blockers)):
        i = find_open(todos, text)
        if i is None:
            todos.append({"text": text, "who": "you", "done": False, "blocking": True})
        else:
            todos[i] = {**todos[i], "blocking": True}
    return {**{k: v for k, v in p.items() if k not in ("nextStep", "blockers")}, "todos": todos}


def load_data(data_dir):
    """读回 (设置, 项目, 事件)。缺的字段用默认值补，格式不对抛 ValueError；事件里解析不了的行跳过并提示。
    项目还是旧格式时转换一次并写回，写回之前把原文件另存为 projects.backup-<日期>.json；
    同一天又转了一次（比如 agent 又写回旧格式）就存成 projects.backup-<日期>-2.json、-3……，已有的备份不动。"""
    settings = read_settings(json.loads((data_dir / SETTINGS).read_text(encoding="utf-8")))
    text = (data_dir / PROJECTS).read_text(encoding="utf-8")
    raw = json.loads(text)
    if not isinstance(raw, dict):
        raise ValueError(f"{PROJECTS}：内容是 {raw!r:.80}，必须是 {{\"项目 id\": 项目}} 这样的对象")
    projects = {pid: read_project(pid, p) for pid, p in raw.items()}
    migrated = {pid: migrate_project(pid, p) for pid, p in projects.items()}
    if migrated != projects:
        stem = f"projects.backup-{datetime.date.today().isoformat()}"
        names = (f"{stem}-{n}.json" if n > 1 else f"{stem}.json" for n in itertools.count(1))
        write_atomic(next(p for p in map(data_dir.joinpath, names) if not p.exists()), text)
        save_projects(data_dir, migrated)
        projects = migrated
    events = []
    for n, line in enumerate((data_dir / EVENTS).read_bytes().splitlines(), 1):  # 逐行解码：手写追加的某行不是 UTF-8 也只跳过这一行
        if not line.strip():
            continue
        try:
            event = json.loads(line.decode("utf-8-sig"))  # -sig 去掉开头的 BOM；UnicodeDecodeError 也是 ValueError
            if not isinstance(event, dict) or not isinstance(event.get("project"), str):  # [1,2]、"x"、123 也是合法 JSON，但不是事件；project 是列表会让 derive() 崩
                raise ValueError
            events.append(event)
        except ValueError:
            print(f"{EVENTS} 第 {n} 行不是合法的 UTF-8 JSON 事件（要有字符串 project），已跳过：{line[:80].decode('utf-8', 'replace')}", file=sys.stderr)
    return settings, projects, events


def git(repo, *args):
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8", errors="replace")  # git 输出是 UTF-8，Windows 默认按 GBK 解码会崩
    return r.stdout.strip() if r.returncode == 0 else ""


def find_repos(folder, depth=DEPTH):
    """folder 本身是仓库就收下，不再往里找；否则往下找 depth 层。.git 是文件的（worktree、子模块）也算。"""
    if (folder / ".git").exists():
        return [folder]
    if depth == 0:
        return []
    try:
        children = sorted(p for p in folder.iterdir() if p.is_dir() and p.name not in SKIP_DIRS and not p.name.startswith("."))
    except OSError:  # 没权限的文件夹跳过，不让整次扫描失败
        return []
    return [r for c in children for r in find_repos(c, depth - 1)]


def collect(roots):
    """扫描所有 roots。同一个仓库的多个 worktree 共用提交记录，只在第一个上计提交数，免得图表重复计算。
    耗时几乎全在启动 git 子进程上，所以多个仓库同时扫；结果顺序和串行扫描一样。"""
    found = [r for root in roots if root.is_dir() for r in find_repos(root)]
    with ThreadPoolExecutor(SCAN_WORKERS) as pool:
        commons = list(pool.map(lambda repo: git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir") or str(repo), found))
        firsts = [commons.index(c) == i for i, c in enumerate(commons)]  # 每组 worktree 里排在最前的那个计提交数
        return [{**s, "gitDir": c} for s, c in zip(pool.map(scan, found, firsts), commons)]


def same_path(p):
    """比较路径用：展开 ~、转绝对路径；Windows 上不分大小写和斜杠方向。"""
    return os.path.normcase(os.path.abspath(os.path.expanduser(p)))


def folder_last(path):
    """普通文件夹里最新的文件修改日期（跳过隐藏文件夹和 SKIP_DIRS）；文件夹不存在或没有文件返回 None。"""
    newest = None
    for top, dirs, files in os.walk(os.path.expanduser(path)):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        for f in files:
            try:
                newest = max(newest or 0, os.path.getmtime(os.path.join(top, f)))
            except OSError:  # 扫描途中被删掉的文件
                pass
    return datetime.date.fromtimestamp(newest).isoformat() if newest else None


def link(projects, repos, owners):
    """归属：项目按关联路径认领扫描到的仓库（同一个 git 目录的 worktree 整组认领）。返回页面用的三组和每个项目的汇总数字。"""
    mine, others = split_by_owner(repos, owners)
    git_dir = {same_path(r["path"]): r["gitDir"] for r in mine}
    claimed = {pid: {git_dir[same_path(p)] for p in proj["paths"] if same_path(p) in git_dir} for pid, proj in projects.items()}
    scanned = {same_path(r["path"]) for r in repos}
    mine = [{**r, "projects": [pid for pid, dirs in claimed.items() if r["gitDir"] in dirs]} for r in mine]
    stats = {}
    for pid, dirs in claimed.items():
        linked = [r for r in mine if r["gitDir"] in dirs]
        # 未推送数按 git 目录取一次：同组 worktree 共用提交，按 worktree 相加会重复计算
        aheads = [a for a in {r["gitDir"]: r["groupAhead"] for r in linked}.values() if a is not None]
        # 没被扫描到的路径当普通文件夹：只用文件修改时间算最后活动；别人的仓库被关联了也不算
        folders = [p for p in projects[pid]["paths"] if same_path(p) not in scanned]
        stats[pid] = {
            "repos": [r["path"] for r in linked],
            "folders": folders,  # 拓扑图里画成文件夹节点
            "daily": [sum(day) for day in zip(*(r["daily"] for r in linked))] if linked else None,
            "dirty": sum(r["dirty"] for r in linked) if linked else None,
            "ahead": sum(aheads) if aheads else None,
            "last": max([r["last"] for r in linked if r["last"]] + [d for d in map(folder_last, folders) if d], default=None),
        }
    return {"projectStats": stats, "repos": mine, "unassigned": [r for r in mine if not r["projects"]], "others": others}


def repo_groups(groups):
    """collect.py --repos 的输出：link() 的结果按 git 目录合并，一组 worktree 一条，按最后提交从新到旧。
    首次梳理时 agent 拿它决定建哪些项目：commits30 只算一次，mine 为假的是别人的仓库。"""
    merged = {}
    for r in [*groups["repos"], *groups["others"]]:
        g = merged.setdefault(r["gitDir"], {"name": r["name"], "paths": [], "owner": r["owner"], "mine": "projects" in r,
                                            "last": None, "lastSubject": "", "commits30": 0, "projects": r.get("projects", [])})
        g["paths"].append(r["path"])
        g["commits30"] += sum(r["daily"])
        if (r["last"] or "") > (g["last"] or ""):
            g["last"], g["lastSubject"] = r["last"], r["lastSubject"]
    for git_dir, g in merged.items():
        # 主 worktree（它的 .git 就是这一组的 git 目录）排第一、名字也用它：agent 只关联第一个路径，临时的 worktree 删掉后项目照样认得这个仓库
        # git 给的是去掉符号链接的真实路径（macOS 的 /var 其实是 /private/var），两边都还原再比
        real = lambda p: same_path(os.path.realpath(os.path.expanduser(p)))
        g["paths"].sort(key=lambda p: real(os.path.join(p, ".git")) != real(git_dir))
        g["name"] = os.path.basename(os.path.normpath(os.path.expanduser(g["paths"][0])))
    return sorted(merged.values(), key=lambda g: g["last"] or "", reverse=True)


def remote_owner(url):
    """https://github.com/owner/repo.git 或 git@github.com:owner/repo.git 里的 owner；本地路径或空返回 None。"""
    m = re.match(r"^(?:\w+://[^/]+/|[^@/\s]+@[^:/]+:)([^/]+)/", url)
    return m.group(1) if m else None


def split_by_owner(repos, owners):
    """origin 属于 owners 里的账号、或者没有远端的，算自己的；其余算别人的。owners 为空时全算自己的。"""
    allowed = {o.lower() for o in owners}
    is_mine = lambda r: not allowed or r["owner"] is None or r["owner"].lower() in allowed
    return [r for r in repos if is_mine(r)], [r for r in repos if not is_mine(r)]


def scan(repo, count_commits=True):
    today = datetime.date.today()
    days = [(today - datetime.timedelta(d)).isoformat() for d in range(DAYS - 1, -1, -1)]
    dates = git(repo, "log", "--all", f"--since={DAYS}.days", "--format=%cd", "--date=short").split() if count_commits else []
    # 当前分支上、任何远端都没有的提交数；没有远端的仓库记为空
    # 每条 git 命令都要启动一个进程（约 8 毫秒），所以能一次问到的就不分两次问
    # 一行是“名字<Tab>地址 (fetch)”，部分克隆的仓库后面还会跟 [blob:none] 这样的标记
    remotes = dict(line.split(" (fetch)")[0].split("\t", 1) for line in git(repo, "remote", "-v").splitlines() if " (fetch)" in line)
    last, _, subject = git(repo, "log", "-1", "--format=%cd%n%s", "--date=short").partition("\n")
    ahead = git(repo, "rev-list", "--count", "HEAD", "--not", "--remotes") if remotes else ""
    # 整个 worktree 组（所有本地分支）里任何远端都没有的提交数，项目汇总用
    # shortcut: 分离 HEAD 上的提交不算，有人反馈再加上各 worktree 的 HEAD
    group_ahead = git(repo, "rev-list", "--count", "--branches", "--not", "--remotes") if ahead else ""
    return {
        "name": repo.name,
        "owner": remote_owner(remotes.get("origin", "")),
        "path": str(repo).replace(str(pathlib.Path.home()), "~"),
        "branch": git(repo, "branch", "--show-current"),
        "last": last or None,
        "lastSubject": subject,
        "dirty": len(git(repo, "status", "--porcelain").splitlines()),
        "ahead": int(ahead) if ahead else None,
        "groupAhead": int(group_ahead) if group_ahead else None,
        "daily": [dates.count(d) for d in days],
    }


def fake_repos(specs):
    """演示用：按 demo.json 里的 repos 编仓库数据，路径都在 ~/code 下。固定随机种子，每次结果一样。"""
    rnd = random.Random(7)
    today = datetime.date.today()
    repos = []
    for s in specs:
        last = s["lastAgo"]
        random_daily = [rnd.choice([1, 2, 3, 5, 8]) if DAYS - 1 - i >= last and rnd.random() < s.get("busy", 0) else 0 for i in range(DAYS)]
        daily = [max(n, 1) if i == DAYS - 1 - last else n for i, n in enumerate(random_daily)]  # 最后一次提交那天至少一个提交，和 last 对得上
        repos.append({
            "name": s["name"], "path": f"~/code/{s['name']}", "branch": "main",
            "last": (today - datetime.timedelta(last)).isoformat(), "lastSubject": "",
            "dirty": s["dirty"], "ahead": s["ahead"], "groupAhead": s["ahead"],  # 演示仓库各自一组
            "daily": daily, "owner": s.get("owner"), "gitDir": f"~/code/{s['name']}/.git",
        })
    return repos


def demo_state():
    """演示用的页面数据：全部来自 demo.json，事件的 ago 换成几天前的时间。不读数据文件夹，不扫描仓库；
    项目的关联路径都要在 demo.json 的 repos 里，否则会被当成普通文件夹去读真实磁盘。"""
    demo = json.loads((HERE / "demo.json").read_text(encoding="utf-8"))
    today = datetime.date.today()
    events = [{**{k: v for k, v in e.items() if k != "ago"}, "at": (today - datetime.timedelta(e["ago"])).isoformat() + "T09:30:00"}
              for e in demo["events"]]
    projects = {pid: {**DEFAULT_PROJECT, **p} for pid, p in demo["projects"].items()}
    state = build({**DEFAULT_SETTINGS, **demo["settings"]}, projects, events, fake_repos(demo["repos"]), today.isoformat())
    return {**state, "briefing": {"date": today.isoformat(), "text": "\n".join(demo["briefing"])}}  # demo.json 里按行写，方便看


def active_order(settings, projects):
    """进行中项目的 id，按先后：设置的 activeOrder 里的在前，其余的按项目文件里的顺序排在后面。"""
    active = [pid for pid, p in projects.items() if p["status"] == "active"]
    listed = [pid for pid in dict.fromkeys(settings["activeOrder"]) if pid in active]
    return listed + [pid for pid in active if pid not in listed]


def derive(settings, projects, events, stats, today):
    """派生规则（页面只显示，不再自己算）：每个项目的当前阶段、下一步、在等谁、最近一条事件、停滞、超出上限；
    现在最该做的、卡点、一眼看全的数字只算进行中的项目。"""
    cutoff = (today - datetime.timedelta(settings["stalledDays"])).isoformat()
    latest = {}
    for e in events:  # 同一时刻的取文件里靠后的一条；at 都是 ISO 本地时间，按字符串比就是按时间比
        if str(e.get("at") or "") >= str(latest.get(e.get("project"), {}).get("at") or ""):
            latest[e.get("project")] = e
    active = active_order(settings, projects)
    over = len(active) > settings["activeLimit"]
    derived, review, do_now = {}, [], {"you": [], "agent": []}
    blockers = {"you": [], "agent": [], "external": []}  # 按在等谁分组，等你的排最前
    kpi = {"you": 0, "agent": 0, "blockers": 0}
    todos, blocked = {}, {}
    for pid, p in projects.items():
        last_event = str(latest.get(pid, {}).get("at") or "")[:10]
        is_active = p["status"] == "active"
        todo = [{**t, "who": "agent" if t["who"] == "claude" else t["who"]} for t in p["todos"] if not t["done"]]  # 旧写法 claude 就是 agent
        blocking = [t for t in todo if t.get("blocking")] if is_active else []  # 没完成的挡路待办就是卡点
        derived[pid] = {
            "stage": next((m["name"] for m in p["milestones"] if not m.get("done")), None),
            "nextStep": next((t for t in todo if t["who"] != "external"), None),  # 等外部的事不算下一步
            "waitingOn": [who for who in blockers if any(t["who"] == who for t in blocking)],  # 不为空就是卡住；卡住的仍然是进行中
            "latestEvent": latest.get(pid),
            # 最后活动（提交，或普通文件夹的修改日期）和最近一条事件都早于期限才算停滞；两样都没有也算
            "stalled": is_active and not any(d and d >= cutoff for d in (stats[pid]["last"], last_event)),
            "overLimit": is_active and over,
        }
        flags = {"stalled": derived[pid]["stalled"], "noTodos": is_active and not todo, "overLimit": derived[pid]["overLimit"]}
        if any(flags.values()):
            review.append({"project": pid, "reasons": [k for k, v in flags.items() if v]})
        todos[pid], blocked[pid] = todo, blocking
    for pid in active:  # 现在最该做的、卡点按项目的先后排
        for side, column in do_now.items():  # 每栏取这个项目里归这一方的第一条
            mine = [t for t in todos[pid] if t["who"] == side]
            kpi[side] += len(mine)
            if mine:
                column.append({"project": pid, "text": mine[0]["text"]})
        for t in blocked[pid]:
            blockers[t["who"]].append({"project": pid, "text": t["text"]})
        kpi["blockers"] += len(blocked[pid])
    return {
        "derived": derived,
        "needsReview": review,
        "doNow": do_now,
        "blockers": blockers,
        "kpi": kpi,
        "activeOrder": active,  # 看板的进行中一列按它排，第一个是焦点
        "activeCount": len(active),
    }


def version_tuple(v):
    """"v0.10.0" 或 "0.10.0" → (0, 10, 0)，按数字比大小（v0.10.0 比 v0.9.0 新）；格式不对抛 ValueError。"""
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", v)
    if not m:
        raise ValueError(f"不是 x.y.z 形式的版本号：{v!r}")
    return tuple(int(x) for x in m.groups())


def update_available(check):
    """上次检查到的版本比当前版本新吗。设置文件可能被手改，格式不对就当没有。"""
    try:
        return bool(check["ok"]) and version_tuple(check["latest"]) > version_tuple(VERSION)
    except (TypeError, KeyError, ValueError):
        return False


def build(settings, projects, events, repos, updated, imported=False):
    """把设置、项目、事件和扫描结果合成页面数据（也是本地服务返回的完整状态）。"""
    today = datetime.date.today()
    repos = sorted(repos, key=lambda r: r["last"] or "", reverse=True)
    groups = link(projects, repos, settings["owners"])
    assert all(len(r["daily"]) == DAYS for r in groups["repos"] + groups["others"])
    return {
        "generated": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "updated": updated,
        "imported": imported,
        "version": VERSION,
        "statuses": list(STATUSES),  # 页面的状态列表和停滞天数上限从这里读，不另写一份
        "maxStalledDays": MAX_STALLED_DAYS,
        "updateAvailable": update_available(settings["lastUpdateCheck"]),
        "days": [(today - datetime.timedelta(d)).isoformat() for d in range(DAYS - 1, -1, -1)],
        **groups,  # projectStats / repos / unassigned / others
        **derive(settings, projects, events, groups["projectStats"], today),
        "settings": settings,
        "projects": projects,
        "events": events,
    }


def scan_roots(roots):
    return collect([pathlib.Path(r).expanduser() for r in roots])


def load_state(data_dir, imported=False, repos=None):
    """每次都重新读数据文件夹；repos 是上次的扫描结果，不给就重新扫描仓库。"""
    settings, projects, events = load_data(data_dir)
    repos = scan_roots(settings["roots"]) if repos is None else repos
    updated = datetime.date.fromtimestamp((data_dir / PROJECTS).stat().st_mtime).isoformat()
    return {**build(settings, projects, events, repos, updated, imported), "briefing": latest_briefing(data_dir)}


def latest_briefing(data_dir):
    """briefings/ 里日期最新的一份 YYYY-MM-DD.md：{"date", "text"}；没有就是 None。每日梳理是可选的，总览上的简报模块只在有简报时出现。"""
    files = sorted(p for p in (data_dir / "briefings").glob("*.md") if re.fullmatch(r"\d{4}-\d\d-\d\d", p.stem) and p.is_file())
    # agent 写坏了编码（比如存成 GBK）也不能让整个看板打不开：认不出的字换成 �；-sig 去掉 PowerShell 写的 BOM
    return {"date": files[-1].stem, "text": files[-1].read_text(encoding="utf-8-sig", errors="replace")} if files else None


def render(data):
    """把页面数据、文案表和更新记录填进模板，返回整页 HTML。都直接写进网页，单个文件就能打开（file:// 读不了旁边的 js 文件），不联网也能看更新记录。"""
    # 三份都是 JSON，< 只会出现在字符串里，全部写成 \u003c：只挡 </ 不够，文字里有 <!--<script> 时浏览器会把后面真正的 </script> 吞掉，整页空白
    safe = lambda text: text.replace("<", "\\u003c")
    payload = safe(json.dumps(data, ensure_ascii=False))
    embed = lambda name: safe((HERE / name).read_text(encoding="utf-8"))
    template = (HERE / "template.html").read_text(encoding="utf-8")
    assert all(f"/*{k}*/null" in template for k in ("DATA", "STRINGS", "CHANGELOG"))
    return (template.replace("/*STRINGS*/null", embed("strings.json")).replace("/*CHANGELOG*/null", embed("changelog.json"))
            .replace("/*DATA*/null", payload))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--repos", action="store_true", help="只扫描，把仓库按 worktree 组输出成 JSON，给 agent 首次梳理用；不生成网页")
    ap.add_argument("--data", default=DATA_DIR, help=f"数据文件夹，默认 {DATA_DIR}")
    args = ap.parse_args()
    if args.demo:
        data = demo_state()
        out = HERE / "demo.html"
        write_atomic(out, render(data))
    else:
        data_dir = pathlib.Path(args.data).expanduser()
        legacy = HERE / "notes.json"
        imported = init_data(data_dir, legacy)
        if imported:
            print(f"已把旧的 {legacy} 导入到 {data_dir}，原文件保留，之后不再读取它。")
        data = load_state(data_dir, imported)
        if args.repos:
            sys.stdout.reconfigure(encoding="utf-8")  # 路径里有中文时，Windows 控制台默认编码会把它写坏
            print(json.dumps(repo_groups(data), ensure_ascii=False, indent=2))
            return
        out = data_dir / PAGE
        save_page(data_dir, data)
    repos, others = data["repos"], data["others"]
    print(f"{out}：{len(repos)} 个仓库，{sum(sum(r['daily']) for r in repos)} 个近 {DAYS} 天提交；其中 {len(data['unassigned'])} 个不属于任何项目；另有 {len(others)} 个别人的仓库不计入统计")


if __name__ == "__main__":
    main()
