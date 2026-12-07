#!/usr/bin/env python3
"""扫描本机 git 仓库，加上 notes.json 里的判断（进度、卡点、待办），把 template.html 填成看板 index.html。

用法：
  python3 collect.py          读 notes.json，生成 index.html
  python3 collect.py --demo   用 notes.example.json 和假的仓库数据生成 demo.html，不碰你的仓库
"""
import datetime
import json
import pathlib
import random
import re
import subprocess
import sys

HERE = pathlib.Path(__file__).parent
DAYS = 30
DEPTH = 2  # roots 下面往里找几层仓库
SKIP_DIRS = {"node_modules", "venv", "__pycache__"}
EMPTY_NOTES = {"updated": "", "roots": ["~/Documents"], "owners": [], "focus": [], "projects": {}}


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
    """扫描所有 roots。同一个仓库的多个 worktree 共用提交记录，只在第一个上计提交数，免得图表重复计算。"""
    seen = set()
    repos = []
    for repo in (r for root in roots if root.is_dir() for r in find_repos(root)):
        common = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir") or str(repo)
        repos.append(scan(repo, count_commits=common not in seen))
        seen.add(common)
    return repos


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
    ahead = git(repo, "rev-list", "--count", "HEAD", "--not", "--remotes") if git(repo, "remote") else ""
    return {
        "name": repo.name,
        "owner": remote_owner(git(repo, "remote", "get-url", "origin")),
        "path": str(repo).replace(str(pathlib.Path.home()), "~"),
        "branch": git(repo, "branch", "--show-current"),
        "last": git(repo, "log", "-1", "--format=%cd", "--date=short") or None,
        "lastSubject": git(repo, "log", "-1", "--format=%s"),
        "dirty": len(git(repo, "status", "--porcelain").splitlines()),
        "ahead": int(ahead) if ahead else None,
        "daily": [dates.count(d) for d in days],
    }


def fake_repos(notes):
    """演示用：按示例里的项目名编几个仓库。固定随机种子，每次结果一样。"""
    rnd = random.Random(7)
    today = datetime.date.today()
    names = list(notes["projects"]) + ["old-experiments", "dotfiles", "scratch"]
    repos = []
    for i, name in enumerate(names):
        tracked = name in notes["projects"]
        daily = [rnd.choice([0, 0, 1, 2, 5, 9]) if tracked and rnd.random() < 0.6 else 0 for _ in range(DAYS)]
        repos.append({
            "name": name, "path": f"~/code/{name}", "branch": "main",
            "last": (today - datetime.timedelta(0 if tracked else 40 * i)).isoformat(), "lastSubject": "",
            "dirty": rnd.randint(0, 6) if tracked else rnd.randint(3, 80),
            "ahead": rnd.randint(0, 12) if tracked else None, "daily": daily, "owner": None,
        })
    repos.append({**repos[-1], "name": "someone-elses-lib", "path": "~/code/someone-elses-lib", "owner": "someone",
                  "daily": [rnd.choice([0, 3, 8]) for _ in range(DAYS)]})
    return repos


def main():
    demo = "--demo" in sys.argv
    notes_path = HERE / ("notes.example.json" if demo else "notes.json")
    if not notes_path.exists():
        notes_path.write_text(json.dumps({**EMPTY_NOTES, "updated": datetime.date.today().isoformat()}, ensure_ascii=False, indent=2), encoding="utf-8")
        print("没找到 notes.json，已建一份空的。在里面填 roots（要扫描的文件夹）和 projects，格式见 notes.example.json。")
    notes = json.loads(notes_path.read_text(encoding="utf-8"))
    if demo:
        repos = fake_repos(notes)
    else:
        roots = [pathlib.Path(r).expanduser() for r in notes.get("roots", EMPTY_NOTES["roots"])]
        repos = collect(roots)
    repos.sort(key=lambda r: r["last"] or "", reverse=True)
    repos, others = split_by_owner(repos, notes.get("owners", []))
    today = datetime.date.today()
    data = {
        "generated": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "days": [(today - datetime.timedelta(d)).isoformat() for d in range(DAYS - 1, -1, -1)],
        "repos": repos,
        "others": others,
        "notes": {**EMPTY_NOTES, **notes},
    }
    assert all(len(r["daily"]) == DAYS for r in repos + others)
    # 数据直接写进网页，单个文件就能打开（file:// 读不了旁边的 js 文件）
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    strings = (HERE / "strings.json").read_text(encoding="utf-8").replace("</", "<\\/")  # 界面文案表
    template = (HERE / "template.html").read_text(encoding="utf-8")
    assert "/*DATA*/null" in template and "/*STRINGS*/null" in template
    out = HERE / ("demo.html" if demo else "index.html")
    out.write_text(template.replace("/*STRINGS*/null", strings).replace("/*DATA*/null", payload), encoding="utf-8")
    print(f"{out.name}：{len(repos)} 个仓库，{sum(sum(r['daily']) for r in repos)} 个近 {DAYS} 天提交；另有 {len(others)} 个别人的仓库不计入统计")


if __name__ == "__main__":
    main()
