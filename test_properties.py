"""属性测试：不写一个个例子，而是说一条“永远成立”的规则，再用大量随机数据和小范围内的全部组合去找反例。
修过的缺陷各对应一条规则（测试名后面的括号里是修它的那次提交）；只能在浏览器里看的缺陷（拖动、闪烁、焦点）这里测不了。
随机数都有固定种子，失败时报出的种子可以重现。运行：python -m unittest test_properties"""
import contextlib
import datetime
import io
import itertools
import json
import pathlib
import random
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

import collect
import serve

TODAY = datetime.date.today()
norm = lambda who: "agent" if who == "claude" else who  # 旧写法 claude 就是 agent
dedupe = lambda xs: list(dict.fromkeys(xs))


def first_open(items, text, key="text"):
    """参照写法：第一条没完成、去掉首尾空白后文字相同的条目的序号。"""
    hits = [i for i, it in enumerate(items) if not it["done"] and it[key].strip() == text]
    return hits[0] if text and hits else None


def expected_order(settings, projects):
    active = [pid for pid, p in projects.items() if p["status"] == "active"]
    listed = [pid for pid in dedupe(settings["activeOrder"]) if pid in active]
    return listed + [pid for pid in active if pid not in listed]


def check_derived(t, settings, projects, events, state):
    """派生结果的全部规则，按规格重新算一遍来对：项目先后、下一步、在等谁、现在最该做的、卡点、数字、需要回顾。"""
    active = [pid for pid, p in projects.items() if p["status"] == "active"]
    order = state["activeOrder"]
    t.assertEqual(sorted(order), sorted(active))  # 进行中的项目一个不多、一个不少、不重复
    t.assertEqual(order, expected_order(settings, projects))
    t.assertEqual(state["activeCount"], len(active))
    cutoff = (TODAY - datetime.timedelta(settings["stalledDays"])).isoformat()
    todo = {pid: [(x["text"], norm(x["who"]), x.get("blocking") is True) for x in p["todos"] if not x["done"]] for pid, p in projects.items()}
    review = {}
    for pid, p in projects.items():
        d, is_active = state["derived"][pid], p["status"] == "active"
        doable = [(text, who) for text, who, _ in todo[pid] if who != "external"]
        t.assertEqual(d["nextStep"] and (d["nextStep"]["text"], d["nextStep"]["who"]), doable[0] if doable else None)
        waiting = {who for _, who, blocking in todo[pid] if blocking} if is_active else set()
        t.assertEqual(d["waitingOn"], [who for who in ("you", "agent", "external") if who in waiting])
        t.assertEqual(d["stage"], next((m["name"] for m in p["milestones"] if not m["done"]), None))
        last = max((str(e.get("at") or "") for e in events if e["project"] == pid), default="")[:10]
        t.assertEqual(d["stalled"], is_active and not last >= cutoff)  # 这里没有仓库，只看事件
        reasons = [r for r, on in (("stalled", d["stalled"]), ("noTodos", is_active and not todo[pid]), ("overLimit", is_active and len(active) > settings["activeLimit"])) if on]
        if reasons:
            review[pid] = reasons
    t.assertEqual(state["needsReview"], [{"project": pid, "reasons": r} for pid, r in review.items()])
    for side in ("you", "agent"):
        mine = {pid: [text for text, who, _ in todo[pid] if who == side] for pid in order}
        t.assertEqual(state["doNow"][side], [{"project": pid, "text": mine[pid][0]} for pid in order if mine[pid]])
        t.assertEqual(state["kpi"][side], sum(map(len, mine.values())))
    for who in ("you", "agent", "external"):
        t.assertEqual(state["blockers"][who], [{"project": pid, "text": text} for pid in order for text, w, blocking in todo[pid] if blocking and w == who])
    t.assertEqual(state["kpi"]["blockers"], sum(map(len, state["blockers"].values())))
    for pid in order:  # 有下一步 ⇔ 两栏里至少一栏有这个项目
        t.assertEqual(bool(state["derived"][pid]["nextStep"]), any(row["project"] == pid for col in state["doNow"].values() for row in col))


def random_todo(rnd, texts=("a", "b", "c", " a ", "d")):
    todo = {"text": rnd.choice(texts), "who": rnd.choice(collect.WHO), "done": rnd.random() < .3}
    return {**todo, "blocking": rnd.choice([True, False, None])} if rnd.random() < .5 else todo


def random_project(rnd):
    return {"title": "T", "tagline": "", "status": rnd.choice(collect.STATUSES), "paths": [],
            "milestones": [{"name": rnd.choice("mn"), "done": rnd.random() < .4} for _ in range(rnd.randrange(3))],
            "todos": [random_todo(rnd) for _ in range(rnd.randrange(5))]}


def random_events(rnd, pids):
    at = lambda: (datetime.datetime.combine(TODAY, datetime.time(9)) - datetime.timedelta(days=rnd.randrange(40), minutes=rnd.randrange(600))).isoformat()
    return [{"project": rnd.choice(pids), "at": rnd.choice([at(), at(), None, ""]), "by": "you", "type": "decision", "text": "x"} for _ in range(rnd.randrange(5))]


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def data_dir(self, settings=None, projects=None, events=b"", name="data"):
        d = self.tmp / name
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir()
        (d / collect.SETTINGS).write_text(json.dumps({**collect.DEFAULT_SETTINGS, **(settings or {})}), encoding="utf-8")
        (d / collect.PROJECTS).write_text(json.dumps(projects or {}, ensure_ascii=False), encoding="utf-8")
        (d / collect.EVENTS).write_bytes(events)
        return d

    def files(self, d):
        return {p.name: p.read_bytes() for p in sorted(d.iterdir())}

    def load(self, d):
        with contextlib.redirect_stderr(io.StringIO()):  # 跳过坏行时的提示不用刷屏
            return collect.load_data(d)


class LoaderProperties(Case):
    def test_bad_event_lines_are_skipped_and_good_ones_keep_their_order(self):
        """事件文件里混进任何坏行，好的事件都一条不少、顺序不变（60ec940、64f9b9c、f0353f3）。"""
        gbk = json.dumps({"project": "p", "text": "中文"}, ensure_ascii=False).encode("gbk")
        bad = [b"\xff\xfe\x00", gbk, b"[1, 2]", b'"x"', b"123", b"null", b'{"project": ["p"]}', b'{"project": 5}', b'{"text": "no project"}', b"{broken", b"", b"   "]
        for seed in range(150):
            rnd, lines, good = random.Random(seed), [], []
            for n in range(rnd.randrange(12)):
                if rnd.random() < .5:
                    event = {"project": rnd.choice("pq"), "n": n, "text": rnd.choice(["x", "中文", "a\nb"])}
                    good.append(event)
                    lines.append((b"\xef\xbb\xbf" if rnd.random() < .2 else b"") + json.dumps(event, ensure_ascii=rnd.random() < .5).encode("utf-8"))
                else:
                    lines.append(rnd.choice(bad))
            raw = b"".join(line + rnd.choice([b"\n", b"\r\n"]) for line in lines)
            d = self.data_dir(events=raw[:-1] if raw and rnd.random() < .3 else raw)  # 有时最后一行没换行
            self.assertEqual(self.load(d)[2], good, seed)

    def test_appending_an_event_never_changes_or_glues_earlier_lines(self):
        """追加事件只在末尾加一行：原来的内容原样在前面，新事件单独成行（60ec940）。"""
        for seed in range(100):
            rnd = random.Random(seed)
            before = b"".join(rnd.choice([b'{"project": "p", "n": 1}', b"junk", b""]) + rnd.choice([b"\n", b"\r\n"]) for _ in range(rnd.randrange(4)))
            before = before[:-1] if before and rnd.random() < .5 else before
            d = self.data_dir(events=before)
            event = {"project": "q", "text": rnd.choice(["x", "中文", 'quote " and \\'])}
            collect.append_event(d, event)
            after = (d / collect.EVENTS).read_bytes()
            self.assertTrue(after.startswith(before), seed)
            self.assertEqual(json.loads(after.splitlines()[-1]), event, seed)
            self.assertEqual(self.load(d)[2][-1], event, seed)

    def test_any_data_file_either_loads_or_is_a_value_error_and_what_loads_always_builds(self):
        """数据文件被手改成任何样子：要么读得出来，要么报 ValueError（说得清哪里不对），不会是别的错；
        读得出来的一定能算出页面数据并填进模板（f5d8d2d、64f9b9c、f0353f3、6db3f1a；非对象的文件原来报 TypeError，这次修的）。"""
        junk = [None, True, False, 0, -1, 3, 10**9, 1.5, "", "x", "active", [], ["a"], [1], {}, {"a": 1}, [{}], [{"text": "a"}], "你好"]
        loaded = 0
        for seed in range(500):
            rnd = random.Random(seed)
            settings = {"roots": []}
            for key in rnd.sample(sorted(collect.DEFAULT_SETTINGS), rnd.randrange(4)):
                settings[key] = rnd.choice(junk)
            settings["roots"] = settings["roots"] if settings["roots"] in ([], None, 3) else []  # 不让它去扫真实的文件夹
            projects = {}
            for pid in rnd.sample("pqr", rnd.randrange(4)):
                projects[pid] = random_project(rnd)
                for key in rnd.sample(["title", "tagline", "status", "paths", "milestones", "todos", "nextStep", "blockers", "extra"], rnd.randrange(3)):
                    projects[pid][key] = rnd.choice(junk)
                if projects[pid]["paths"] == ["a"]:
                    projects[pid]["paths"] = []  # 同上，不读真实磁盘
                if rnd.random() < .05:
                    projects[pid] = rnd.choice(junk)
            d = self.data_dir(name=f"d{seed}")
            (d / collect.SETTINGS).write_text(json.dumps(rnd.choice(junk) if rnd.random() < .05 else settings), encoding="utf-8")
            (d / collect.PROJECTS).write_text(json.dumps(rnd.choice(junk) if rnd.random() < .05 else projects) if rnd.random() < .97 else "{not json", encoding="utf-8")
            (d / collect.EVENTS).write_text("".join(json.dumps(rnd.choice([{"project": rnd.choice("pqz"), "at": rnd.choice(junk)}, rnd.choice(junk)])) + "\n" for _ in range(rnd.randrange(3))), encoding="utf-8")
            try:
                data = self.load(d)
            except ValueError:
                continue
            loaded += 1
            self.assertIn('"derived"', collect.render(collect.build(*data, [], "2026-12-07")), seed)
            self.assertEqual(self.load(d), data, seed)  # 再读一次结果一样
        self.assertGreater(loaded, 50)  # 不然上面什么也没验到

    def test_stalled_days_are_accepted_up_to_the_cap_and_never_crash_the_build(self):
        """停滞天数从 0 到上限都能算，超过上限在读设置时就拒绝，不会算到公元前去（f0353f3）。"""
        cap = collect.MAX_STALLED_DAYS
        for days in [0, 1, 13, 14, cap - 1, cap, cap + 1, 10**9, -1, *random.Random(0).sample(range(cap), 30)]:
            d = self.data_dir({"stalledDays": days}, {"p": {"status": "active"}})
            if 0 <= days <= cap:
                self.assertTrue(collect.build(*self.load(d), [], "x")["derived"]["p"]["stalled"])
            else:
                with self.assertRaises(ValueError):
                    self.load(d)

    def test_whatever_a_v01_notes_file_holds_the_import_always_loads(self):
        """v0.1 的 notes.json 里里程碑、待办缺字段或类型不对，导入出来的项目也一定读得回来，卡点都成了挡路的待办（74efb44）。"""
        junk = [None, True, 0, 5, "", "x", " y ", ["z"], {"k": 1}]
        for seed in range(200):
            rnd, notes = random.Random(seed), {"projects": {}}
            item = lambda keys: {k: rnd.choice(junk) for k in rnd.sample(keys, rnd.randrange(len(keys) + 1))}
            for pid in rnd.sample("pqr", rnd.randrange(4)):
                notes["projects"][pid] = {
                    **item(["title", "tagline", "status", "stage", "focus"]),
                    "milestones": [item(["name", "done"]) for _ in range(rnd.randrange(3))],
                    "todos": [{**item(["text", "done"]), "who": rnd.choice(["你", "you", "Claude", None])} for _ in range(rnd.randrange(3))],
                    "blockers": [rnd.choice(junk) for _ in range(rnd.randrange(3))],
                }
            projects = collect.import_notes(notes, [])[1]
            for pid, p in projects.items():
                self.assertEqual(collect.read_project(pid, p), p, seed)  # 读得回来，而且不用再补什么
                self.assertFalse({"nextStep", "blockers"} & set(p), seed)
                blocking = {t["text"].strip() for t in p["todos"] if not t["done"] and t.get("blocking")}
                self.assertEqual(blocking, {str(b).strip() for b in notes["projects"][pid]["blockers"]} - {""}, seed)

    def test_versions_compare_as_numbers_and_update_links_are_https_or_nothing(self):
        """版本号按数字比（0.10.0 比 0.9.0 新）；检查结果被改成任何样子都只回答“有没有新版本”，下载链接不是 https 就不要（6db3f1a）。"""
        rnd = random.Random(0)
        for _ in range(300):
            a, b = (tuple(rnd.choice([0, 1, 2, 9, 10, 11, 100]) for _ in range(3)) for _ in range(2))
            text = lambda v: rnd.choice(["", "v"]) + ".".join(map(str, v))
            self.assertEqual(collect.version_tuple(text(a)) > collect.version_tuple(text(b)), a > b)
            self.assertEqual(collect.update_available({"ok": True, "latest": text(a)}), a > collect.version_tuple(collect.VERSION))
        for check in [None, 5, "x", [], {}, {"ok": True}, {"ok": True, "latest": None}, {"ok": True, "latest": "1.2"}, {"ok": False, "latest": "99.0.0"}, {"ok": True, "latest": ["9.9.9"]}]:
            self.assertFalse(collect.update_available(check), check)
        for link in ["https://example.com/a.zip", "http://example.com/a.zip", "javascript:alert(1)", "HTTPS://x", " https://x", "", None, 5, ["https://x"]]:
            zip_link = collect.read_settings({"lastUpdateCheck": {"ok": True, "zip": link}})["lastUpdateCheck"]["zip"]
            self.assertEqual(zip_link, link if isinstance(link, str) and link.startswith("https://") else None)

    def test_no_text_in_the_data_can_end_or_swallow_the_page_script(self):
        """数据里写什么文字都不会让浏览器提前结束或吞掉页面脚本：嵌进网页的那一段里一个 < 都没有，读回来和原来一字不差
        （这次找到的反例：待办里写 <!--<script>，整页空白）。"""
        pieces = ["</script>", "<!--", "<script>", "-->", "<", ">", "\\", '"', "\u2028", "中", " ", "/*DATA*/null", "/*STRINGS*/null", "\\u003c"]
        for seed in range(150):
            rnd = random.Random(seed)
            text = "".join(rnd.choice(pieces) for _ in range(rnd.randrange(1, 8)))
            data = {"text": text, text: [text]}
            script = collect.render(data).split("<script>window.DATA = ")[1].split("</script>")[0]
            self.assertNotIn("<", script, seed)
            self.assertEqual(json.loads(script.split("; window.STRINGS = ")[0]), data, seed)

    def test_concurrent_writers_never_leave_a_torn_file_or_a_temp_file(self):
        """几个写入同时进行，读到的永远是某一次完整写下的内容，也不留临时文件（60ec940）。"""
        target, texts, wrong = self.tmp / "x.json", [str(n) * 50000 for n in range(8)], []
        collect.write_atomic(target, texts[0])
        def read():
            for _ in range(150):
                if target.read_text(encoding="utf-8") not in texts:
                    wrong.append("torn")
        def write(text):
            try:
                for _ in range(15):
                    collect.write_atomic(target, text)
            except Exception as e:  # 线程里的异常不会自己让测试失败
                wrong.append(repr(e))
        threads = [threading.Thread(target=write, args=[t]) for t in texts] + [threading.Thread(target=read)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual((wrong, [p.name for p in self.tmp.iterdir()]), ([], ["x.json"]))


class MigrationProperties(Case):
    def test_migration_keeps_every_text_adds_no_duplicate_and_is_done_in_one_pass(self):
        """旧格式换新格式，小范围内的全部组合：原来的待办一条不少、相对顺序不变；下一步成为排第一的没完成的待办；
        每条卡点都是没完成的挡路待办；不产生新的重复；再转一次不变（规格的迁移规则，c1d1ea4）。"""
        options = [{"text": text, "who": who, "done": done} for text in ("a", "b") for who in ("you", "external") for done in (False, True)]
        steps = [..., None, "", "  ", "a", " a ", "c"]  # ... = 没有这个字段
        blockers = [..., None, [], ["a"], ["a", "a"], ["b", "a"], ["c", " "], [" c ", "c"]]
        count = 0
        for n in range(3):
            for todos in itertools.product(options, repeat=n):
                for step, blocked in itertools.product(steps, blockers):
                    old = {"status": "active", "todos": [dict(t) for t in todos], **({} if step is ... else {"nextStep": step}), **({} if blocked is ... else {"blockers": blocked})}
                    new = collect.migrate_project("p", old)
                    count += 1
                    self.assertEqual(collect.migrate_project("p", new), new)
                    self.assertFalse({"nextStep", "blockers"} & set(new))
                    self.assertEqual(collect.read_project("p", new)["todos"], new["todos"])
                    want_step = (step or "").strip() if step is not ... else ""
                    want_blocked = dedupe(b.strip() for b in (blocked or []) if b.strip()) if blocked is not ... else []
                    open_texts = lambda p: [t["text"] for t in p["todos"] if not t["done"]]
                    if want_step:
                        self.assertEqual(open_texts(new)[0], want_step)
                    self.assertLessEqual(set(want_blocked), {t["text"] for t in new["todos"] if not t["done"] and t.get("blocking")})
                    # 新出现的文字只可能来自下一步和卡点，而且只在原来没有这条没完成的待办时才新加：不产生新的重复
                    added = [text for text in dedupe([want_step, *want_blocked]) if text and text not in open_texts(old)]
                    self.assertEqual(sorted(open_texts(new)), sorted(open_texts(old) + added))
                    # 原来的待办都还在，除了下一步被挪到最前，相对顺序不变；只可能多一个挡路标记
                    strip = lambda p: [(t["text"], t["who"], t["done"]) for t in p["todos"]]
                    kept = [t for t in strip(new) if t[0] not in added or t in strip(old)]
                    moved = next((t for t in strip(old) if not t[2] and t[0] == want_step), None)
                    self.assertEqual(kept, ([moved] if moved else []) + [t for i, t in enumerate(strip(old)) if not (moved and i == strip(old).index(moved))])
        self.assertGreater(count, 4000)

    def test_every_migration_backs_up_the_exact_old_file_and_never_overwrites_a_backup(self):
        """每次转换前，原文件一字不差地另存一份；同一天转几次就有几份，已有的备份不动；转完再读不再写任何东西（c1d1ea4）。"""
        for seed in range(25):
            rnd, d, written = random.Random(seed), self.data_dir(name=f"m{seed}"), []
            for _ in range(rnd.randrange(1, 5)):
                old = json.dumps({"p": {"status": "active", "nextStep": rnd.choice(["x", "", None]), "blockers": rnd.sample(["a", "b"], rnd.randrange(3)), "n": rnd.random()}})
                (d / collect.PROJECTS).write_text(old, encoding="utf-8")
                written.append(old)
                self.load(d)
                settled = self.files(d)
                self.load(d)
                self.assertEqual(self.files(d), settled, seed)
                self.assertEqual(sorted(p.read_text(encoding="utf-8") for p in d.glob("projects.backup-*.json")), sorted(written), seed)


class DeriveProperties(Case):
    def test_the_active_order_is_always_a_permutation_of_the_active_projects(self):
        """三个项目的全部状态组合 × 设置里长度不超过 4 的全部先后（含重复和不存在的 id）：
        算出的先后恰好是进行中的项目各一次，设置里排过的在前、保持设置里的顺序。"""
        for statuses in itertools.product(("active", "paused", "done"), repeat=3):
            projects = {pid: {"status": s} for pid, s in zip("pqr", statuses)}
            active = [pid for pid in projects if projects[pid]["status"] == "active"]
            for n in range(5):
                for saved in itertools.product("pqrz", repeat=n):
                    order = collect.active_order({"activeOrder": list(saved)}, projects)
                    self.assertEqual(sorted(order), active)
                    listed = [pid for pid in dedupe(saved) if pid in active]
                    self.assertEqual(order[:len(listed)], listed)
                    self.assertEqual(order[len(listed):], [pid for pid in active if pid not in listed])

    def test_one_project_with_every_to_do_list_up_to_three(self):
        """一个进行中的项目，长度不超过 3 的全部待办列表（办的人 4 种 × 完成与否 × 挡路 3 种写法）：派生规则条条成立（c1d1ea4：claude 按 agent 报）。"""
        shapes = [{"who": who, "done": done, **({} if blocking is ... else {"blocking": blocking})}
                  for who in collect.WHO for done in (False, True) for blocking in (..., True, None)]
        settings = dict(collect.DEFAULT_SETTINGS)
        for n in range(4):
            for combo in itertools.product(shapes, repeat=n):
                projects = {"p": collect.read_project("p", {"status": "active", "todos": [{"text": f"t{i}", **shape} for i, shape in enumerate(combo)]})}
                state = collect.build(settings, projects, [], [], "x")
                check_derived(self, settings, projects, [], state)
                self.assertNotIn('"claude"', json.dumps({k: state[k] for k in ("derived", "doNow", "blockers")}))

    def test_random_boards_obey_every_derivation_rule(self):
        for seed in range(400):
            rnd = random.Random(seed)
            projects = {pid: random_project(rnd) for pid in rnd.sample("pqrst", rnd.randrange(6))}
            settings = {**collect.DEFAULT_SETTINGS, "activeLimit": rnd.randrange(4), "stalledDays": rnd.choice([0, 1, 14, 30, 36500]),
                        "activeOrder": [rnd.choice("pqrstz") for _ in range(rnd.randrange(5))]}
            events = random_events(rnd, "pqz")
            with self.subTest(seed=seed):
                check_derived(self, settings, projects, events, collect.build(settings, projects, events, [], "x"))

    def test_unpushed_commits_count_once_per_worktree_group_however_many_worktrees_are_linked(self):
        """一个仓库有几个 worktree、项目关联了其中几个，未推送数都只按这个仓库算一次，整组 worktree 都归这个项目（76cfaed）。"""
        for seed in range(200):
            rnd, repos, groups = random.Random(seed), [], {}
            for g in range(rnd.randrange(1, 4)):
                groups[f"/nonexistent-panorama/g{g}/.git"] = rnd.choice([None, 0, 1, 5])
                for w in range(rnd.randrange(1, 4)):
                    repos.append({"name": f"g{g}w{w}", "owner": None, "path": f"/nonexistent-panorama/g{g}/w{w}", "gitDir": f"/nonexistent-panorama/g{g}/.git",
                                  "daily": [0] * collect.DAYS, "dirty": 1, "last": None, "ahead": rnd.choice([None, 0, 3]), "groupAhead": groups[f"/nonexistent-panorama/g{g}/.git"]})
            paths = rnd.sample([r["path"] for r in repos], rnd.randrange(len(repos) + 1))
            stats = collect.link({"p": {"paths": paths}}, repos, [])["projectStats"]["p"]
            claimed = {r["gitDir"] for r in repos if r["path"] in paths}
            counts = [groups[g] for g in claimed if groups[g] is not None]
            self.assertEqual(stats["ahead"], sum(counts) if counts else None, seed)
            self.assertEqual(stats["repos"], [r["path"] for r in repos if r["gitDir"] in claimed], seed)


FIELDS = {"statusChange": ["reason"], "todoDone": ["text", "reason"], "milestoneDone": ["text", "reason"], "decision": ["text", "reason"],
          "todoAdd": ["text"], "todoMove": ["text", "before"], "todoBlocking": ["text"]}


def model(settings, projects, action):
    """操作的参照实现：只按规格算，不读写文件。返回 (新设置, 新项目, 新增的事件（不含时间）)，不合法时返回错误代码。"""
    kind = action["type"]
    if kind == "projectOrder":
        order = action.get("order")
        if not isinstance(order, list) or not all(isinstance(x, str) for x in order):
            return "badRequest"
        if any(x not in projects for x in order):
            return "unknownProject"
        return {**settings, "activeOrder": [x for x in dedupe(order) if projects[x]["status"] == "active"]}, projects, []
    if kind == "settings":
        limit = action.get("activeLimit")
        return ({**settings, "activeLimit": limit}, projects, []) if type(limit) is int and limit >= 1 else "badLimit"
    pid = action.get("project")
    if not isinstance(pid, str) or pid not in projects:
        return "unknownProject"
    if not all(isinstance(action.get(f, ""), str) for f in FIELDS[kind]):
        return "badRequest"
    text, reason, p = action.get("text", "").strip(), action.get("reason", "").strip(), projects[pid]
    event = lambda **content: [{"project": pid, "by": "you", "type": kind, **content, **({"reason": reason} if reason else {})}]
    change = lambda **fields: {**projects, pid: {**p, **fields}}
    if kind == "statusChange":
        to = action.get("status")
        if not isinstance(to, str) or to not in collect.STATUSES:
            return "badStatus"
        if to == p["status"]:
            return settings, projects, []
        new = {**settings, "activeOrder": [x for x in expected_order(settings, projects) if x != pid] + [pid]} if to == "active" else settings
        return new, change(status=to), event(**{"from": p["status"], "to": to})
    if kind == "decision":
        return (settings, projects, event(text=text)) if text else "emptyText"
    if kind in ("todoDone", "milestoneDone"):
        field, key = ("todos", "text") if kind == "todoDone" else ("milestones", "name")
        i = first_open(p[field], text, key)
        if i is None:
            return "unknownItem"
        return settings, change(**{field: [{**it, "done": True} if n == i else it for n, it in enumerate(p[field])]}), event(text=text)
    todos, i = p["todos"], first_open(p["todos"], text)
    if kind == "todoAdd":
        if not isinstance(action.get("blocking", False), bool):
            return "badRequest"
        if action.get("who") not in ("you", "agent", "external"):
            return "badWho"
        if not text:
            return "emptyText"
        if i is not None:
            return "duplicateTodo"
        return settings, change(todos=todos + [{"text": text, "who": action["who"], "done": False, **({"blocking": True} if action.get("blocking") else {})}]), []
    if kind == "todoBlocking":
        if not isinstance(action.get("blocking"), bool):
            return "badRequest"
        if i is None:
            return "unknownItem"
        return settings, change(todos=[{**t, "blocking": action["blocking"]} if n == i else t for n, t in enumerate(todos)]), []
    before = action.get("before", "").strip()  # todoMove
    if i is None or before and (before == text or first_open(todos, before) is None):
        return "unknownItem"
    rest = todos[:i] + todos[i + 1:]
    at = first_open(rest, before) if before else len(rest)
    return settings, change(todos=rest[:at] + [todos[i]] + rest[at:]), []


def random_action(rnd, projects):
    """多数是合法的操作；有时把一个字段弄坏，或者指向不存在的项目、待办。"""
    pid = rnd.choice(sorted(projects))
    texts = [t["text"] for t in projects[pid]["todos"] if not t["done"]] + ["zzz"]
    pad = lambda s: rnd.choice(["", " "]) + s + rnd.choice(["", "  "])
    kind = rnd.choice([*FIELDS, "projectOrder", "settings"])
    action = {"type": kind, "project": pid, **{
        "statusChange": {"status": rnd.choice(collect.STATUSES), "reason": rnd.choice(["", " why "])},
        "todoDone": {"text": pad(rnd.choice(texts)), "reason": rnd.choice(["", "ok"])},
        "milestoneDone": {"text": rnd.choice(["m", "n", "zzz"])},
        "decision": {"text": rnd.choice(["go", " go ", "", "  "])},
        "todoAdd": {"text": pad(rnd.choice(["a", "b", "new", "newer", ""])), "who": rnd.choice(collect.WHO_WRITTEN), **({"blocking": rnd.random() < .5} if rnd.random() < .5 else {})},
        "todoMove": {"text": pad(rnd.choice(texts)), **({"before": pad(rnd.choice(texts))} if rnd.random() < .7 else {})},
        "todoBlocking": {"text": pad(rnd.choice(texts)), "blocking": rnd.random() < .5},
        "projectOrder": {"order": [rnd.choice(sorted(projects)) for _ in range(rnd.randrange(5))]},
        "settings": {"activeLimit": rnd.choice([1, 2, 5])},
    }[kind]}
    if kind == "settings":
        del action["project"]
    if rnd.random() < .2:  # 弄坏一个字段
        key = rnd.choice(sorted(set(action) - {"type"}))
        action[key] = rnd.choice([None, 5, True, "nope", ["nope"], "claude", 0, "3"])
    return action


class ActionProperties(Case):
    def test_random_action_sequences_match_the_model_and_keep_every_invariant(self):
        """60 块随机看板各做 40 步随机操作（合法的、弄坏的都有），每一步都检查：
        结果和参照实现一模一样（改了什么、没改什么、错误代码）；失败的操作不改任何文件；事件只在末尾增加；
        重复的待办不会变多；文件随时读得回来；派生规则条条成立（c1d1ea4：项目先后只存进行中的、不重复；重新进行中的排最后）。"""
        steps = 0
        for seed in range(60):
            rnd = random.Random(seed)
            d = self.data_dir({"activeOrder": [rnd.choice("pqrz") for _ in range(rnd.randrange(4))], "activeLimit": rnd.randrange(1, 4)},
                              {pid: random_project(rnd) for pid in "pqr"}, name=f"a{seed}")
            for step in range(40):
                settings, projects, events = self.load(d)
                action, before = random_action(rnd, projects), self.files(d)
                want = model(settings, projects, action)
                try:
                    serve.ACTIONS[action["type"]](d, action)
                    got = None
                except serve.ActionError as e:
                    got = e.args[0]
                after, where = self.files(d), (seed, step, action)
                self.assertTrue(after[collect.EVENTS].startswith(before[collect.EVENTS]), where)
                self.assertEqual(set(after), set(before), where)  # 不多出文件：没有临时文件，没有不该有的备份
                new_settings, new_projects, new_events = self.load(d)
                if isinstance(want, str):
                    self.assertEqual(got, want, where)
                    self.assertEqual(after, before, where)
                else:
                    self.assertIsNone(got, where)
                    self.assertEqual((new_settings, new_projects), want[:2], where)
                    self.assertEqual([{k: v for k, v in e.items() if k != "at"} for e in new_events[len(events):]], want[2], where)
                    self.assertEqual(new_events[:len(events)], events, where)
                duplicates = lambda ps: {pid: len(ts) - len(set(ts)) for pid, p in ps.items() for ts in [[t["text"].strip() for t in p["todos"] if not t["done"]]]}
                self.assertTrue(all(duplicates(new_projects)[pid] <= n for pid, n in duplicates(projects).items()), where)
                check_derived(self, new_settings, new_projects, new_events, collect.build(new_settings, new_projects, new_events, [], "x"))
                steps += not isinstance(want, str)
        self.assertGreater(steps, 1000)  # 合法的操作要占多数，不然上面主要在测拒绝


class ServerProperties(Case):
    def setUp(self):
        super().setUp()
        quiet = mock.patch.object(serve.Handler, "log_message", lambda *args: None)  # 几百条请求记录不用刷屏
        quiet.start()
        self.addCleanup(quiet.stop)

    def serve(self, d):
        server = serve.make_server(d, 0)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def request(self, url, body=None):
        req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode("utf-8"), headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8")

    def test_only_api_state_and_scan_settings_rescan_and_the_page_says_when_it_is_stale(self):
        """随机的一串请求里，重新扫描仓库的只有：启动后的第一次请求、不带 ?cached 的 /api/state、改了扫描文件夹或账号的设置。
        页面、操作、?cached 都用上次的结果；页面用了旧结果就带 stale，让它自己去要新的（fa8441a，和这次的秒开）。"""
        for seed in range(8):
            rnd, base, scans = random.Random(seed), self.serve(self.data_dir({"roots": []}, {"p": {"status": "active"}}, name=f"s{seed}")), []
            with mock.patch.object(collect, "scan_roots", side_effect=lambda roots: scans.append(1) or []):
                expected, owner = 0, 0
                for step in range(25):
                    kind = rnd.choice(["page", "page?cached", "state", "state?cached", "action", "owners", "bad"])
                    first = expected == 0
                    if kind.startswith("page"):
                        status, body = self.request(base + "/" + kind[4:])
                        self.assertIn('"stale": true' if kind == "page" and not first else '"stale": false', body, (seed, step))
                        expected += first
                    elif kind.startswith("state"):
                        status, _ = self.request(base + "/api/" + kind)
                        expected += first or kind == "state"
                    elif kind == "action":
                        status, _ = self.request(base + "/api/action", {"type": "decision", "project": "p", "text": "go"})
                        expected += first
                    elif kind == "owners":
                        owner += 1
                        status, _ = self.request(base + "/api/action", {"type": "settings", "owners": [f"someone{owner}"]})
                        expected += 1
                    else:
                        status, _ = self.request(base + "/api/action", {"type": "todoDone", "project": "nope", "text": "x"})
                        self.assertEqual(status, 400)
                        continue  # 被拒绝的操作不读扫描结果
                    self.assertEqual((status, len(scans)), (200, expected), (seed, step, kind))

    def test_a_broken_data_file_is_reported_and_the_server_recovers_when_it_is_fixed(self):
        """数据文件坏成任何样子，页面和接口都回 500 说明原因，连接不断；修好后马上恢复（a193d4b）。"""
        d = self.data_dir({"roots": []}, {"p": {"status": "active"}})
        base, good = self.serve(d), self.files(d)
        broken = ["{not json", "[]", "null", '"x"', "", '{"p": 5}', '{"p": {"status": "nope"}}', '{"p": {"todos": [{"text": 1}]}}', '{"p": {"paths": "x"}}', '{"p": {"nextStep": 5}}', "﻿{}"]
        for name, text in itertools.product([collect.PROJECTS, collect.SETTINGS], broken):
            (d / name).write_text(text, encoding="utf-8")
            try:
                with contextlib.redirect_stderr(io.StringIO()):
                    collect.load_data(d)
                continue  # 这一种其实读得出来（比如设置写成 {} 以外的合法内容）
            except ValueError:
                pass
            status, body = self.request(base + "/api/state")
            self.assertEqual((status, json.loads(body)["error"]), (500, "dataError"), (name, text))
            self.assertEqual(self.request(base + "/")[0], 500, (name, text))
            self.assertEqual(self.request(base + "/api/action", {"type": "decision", "project": "p", "text": "x"})[0], 500, (name, text))
            (d / name).write_bytes(good[name])
            self.assertEqual(self.request(base + "/api/state")[0], 200, (name, text))

    def test_removed_actions_always_explain_themselves_and_change_nothing(self):
        """v0.4 去掉的两个操作，带什么内容来都回 nextStepRemoved，文件不动（c1d1ea4）。"""
        d = self.data_dir({"roots": []}, {"p": {"status": "active", "todos": [{"text": "a", "who": "you", "done": False}]}})
        base, before, rnd = self.serve(d), self.files(d), random.Random(0)
        for _ in range(40):
            extra = {k: rnd.choice([None, 5, "a", "p", ["x"], {}]) for k in rnd.sample(["project", "text", "reason", "status", "who"], rnd.randrange(6))}
            status, body = self.request(base + "/api/action", {**extra, "type": rnd.choice(serve.REMOVED)})
            self.assertEqual((status, json.loads(body)), (400, {"error": "nextStepRemoved"}), extra)
        self.assertEqual({k: v for k, v in self.files(d).items() if k != collect.PAGE}, before)

    def test_many_page_loads_at_once_migrate_old_data_exactly_once(self):
        """旧格式的数据被几个请求同时读到，也只转换一次、只留一份备份，内容就是原文件（c1d1ea4：读也要排队）。"""
        for n in range(5):
            old = json.dumps({"p": {"status": "active", "nextStep": "ship it", "blockers": ["wait for review"]}})
            d = self.data_dir({"roots": []}, name=f"c{n}")
            (d / collect.PROJECTS).write_text(old, encoding="utf-8")
            base, results = self.serve(d), []
            threads = [threading.Thread(target=lambda path=path: results.append(self.request(base + path)[0])) for path in ["/", "/api/state", "/?cached", "/api/state"]]  # 不超过 5 个：服务的等待队列只有 5
            [t.start() for t in threads]
            [t.join() for t in threads]
            self.assertEqual(results, [200] * 4)
            self.assertEqual([p.read_text(encoding="utf-8") for p in d.glob("projects.backup-*.json")], [old])
            self.assertEqual([t["text"] for t in self.load(d)[1]["p"]["todos"]], ["ship it", "wait for review"])


if __name__ == "__main__":
    unittest.main()
