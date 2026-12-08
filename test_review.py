"""派生规则的测试：停滞、需要回顾、现在最该做的、当前阶段、最近一条事件。都看 build() 给出的页面数据（也是服务返回的完整状态）。"""
import datetime
import unittest

import collect

TODAY = datetime.date.today()


def day(n):
    """n 天前的日期，ISO 格式。"""
    return (TODAY - datetime.timedelta(n)).isoformat()


def repo(name, last):
    return {"name": name, "path": f"~/code/{name}", "gitDir": f"~/code/{name}/.git", "owner": None, "branch": "main",
            "last": last, "lastSubject": "", "dirty": 0, "ahead": None, "groupAhead": None, "daily": [0] * collect.DAYS}


def todo(text, who="you", done=False, blocking=None):
    return {"text": text, "who": who, "done": done, **({} if blocking is None else {"blocking": blocking})}


def project(status="active", todos=("写文案",), paths=(), milestones=()):
    """todos 里可以直接写文字（由你办、没完成），也可以写 todo(...)。"""
    return {**collect.DEFAULT_PROJECT, "title": "x", "status": status, "paths": list(paths), "milestones": list(milestones),
            "todos": [todo(t) if isinstance(t, str) else t for t in todos]}


def event(pid, days_ago, **kw):
    return {"project": pid, "at": day(days_ago) + "T09:00:00", "by": "you", "type": "decision", "text": "d", **kw}


def state(projects, events=(), repos=(), **settings):
    return collect.build({**collect.DEFAULT_SETTINGS, **settings}, projects, list(events), list(repos), day(0))


class StalledTest(unittest.TestCase):
    def stalled(self, events=(), repos=(), **kw):
        s = state({"p": project(**kw)}, events, repos, stalledDays=14)
        return s["derived"]["p"]["stalled"]

    def test_commit_exactly_on_the_cutoff_day_is_not_stalled(self):
        self.assertFalse(self.stalled(repos=[repo("p", day(14))], paths=["~/code/p"]))

    def test_only_old_commits_and_no_events_is_stalled(self):
        self.assertTrue(self.stalled(repos=[repo("p", day(15))], paths=["~/code/p"]))

    def test_only_a_recent_event_is_not_stalled(self):
        self.assertFalse(self.stalled(events=[event("p", 14)]))

    def test_only_an_old_event_is_stalled(self):
        self.assertTrue(self.stalled(events=[event("p", 15)]))

    def test_old_commit_but_recent_event_is_not_stalled(self):
        self.assertFalse(self.stalled(events=[event("p", 2)], repos=[repo("p", day(30))], paths=["~/code/p"]))

    def test_no_activity_at_all_is_stalled(self):
        self.assertTrue(self.stalled())

    def test_only_active_projects_can_be_stalled(self):
        self.assertFalse(self.stalled(status="paused", events=[event("p", 30)]))

    def test_other_projects_events_do_not_count(self):
        self.assertTrue(self.stalled(events=[event("q", 0)]))


class NeedsReviewTest(unittest.TestCase):
    def test_reasons_stalled_and_no_todos(self):
        s = state({
            "ok": project(),
            "quiet": project(todos=[]),
            "alldone": project(todos=[todo("发布", done=True)]),
            "idle": project(todos=[]),  # 停滞
            "idea": project(status="idea", todos=[]),
        }, [event("ok", 0), event("quiet", 0), event("alldone", 0), event("idea", 30)], activeLimit=5)
        self.assertEqual(s["needsReview"], [
            {"project": "quiet", "reasons": ["noTodos"]},
            {"project": "alldone", "reasons": ["noTodos"]},
            {"project": "idle", "reasons": ["stalled", "noTodos"]},
        ])

    def test_exactly_at_the_limit_is_not_over(self):
        s = state({"a": project(), "b": project(), "c": project(status="paused")}, [event("a", 0), event("b", 0)], activeLimit=2)
        self.assertEqual(s["needsReview"], [])
        self.assertEqual(s["activeCount"], 2)
        self.assertFalse(s["derived"]["a"]["overLimit"])

    def test_over_the_limit_lists_every_active_project(self):
        s = state({"a": project(), "b": project(), "c": project(status="paused"), "d": project(todos=[])},
                  [event(x, 0) for x in "abcd"], activeLimit=2)
        self.assertEqual(s["activeCount"], 3)
        self.assertEqual(s["needsReview"], [
            {"project": "a", "reasons": ["overLimit"]},
            {"project": "b", "reasons": ["overLimit"]},
            {"project": "d", "reasons": ["noTodos", "overLimit"]},
        ])
        self.assertEqual([pid for pid, d in s["derived"].items() if d["overLimit"]], ["a", "b", "d"])


class NextStepTest(unittest.TestCase):
    def next_step(self, todos):
        return state({"p": project(todos=todos)})["derived"]["p"]["nextStep"]

    def test_is_the_first_todo_in_the_list(self):
        self.assertEqual(self.next_step(["定价", "写文案", "提交审核"]), todo("定价"))

    def test_legacy_claude_is_given_as_agent(self):
        self.assertEqual(self.next_step([todo("写文案", "claude")])["who"], "agent")

    def test_skips_todos_that_are_done(self):
        self.assertEqual(self.next_step([todo("定价", done=True), todo("写文案", "agent"), "提交审核"]), todo("写文案", "agent"))

    def test_skips_todos_waiting_on_someone_else(self):
        self.assertEqual(self.next_step([todo("等平台审核", "external"), todo("写文案", "agent"), "定价"]), todo("写文案", "agent"))
        self.assertIsNone(self.next_step([todo("等平台审核", "external")]))

    def test_is_none_when_nothing_is_left(self):
        self.assertIsNone(self.next_step([]))
        self.assertIsNone(self.next_step([todo("定价", done=True)]))


class DoNowTest(unittest.TestCase):
    def test_two_columns_with_the_first_open_todo_of_each_side_per_active_project(self):
        s = state({
            "a": project(todos=[todo("截图", "agent", done=True), todo("写文案", "agent"), "定价", "签协议", todo("做图标", "agent")]),
            "b": project(todos=[todo("比较地图服务", "claude")]),  # 旧写法 claude 就是 agent
            "c": project(todos=["拍照"]),
            "empty": project(todos=[]),
        }, activeLimit=9)
        self.assertEqual(s["doNow"], {
            "you": [{"project": "a", "text": "定价"}, {"project": "c", "text": "拍照"}],
            "agent": [{"project": "a", "text": "写文案"}, {"project": "b", "text": "比较地图服务"}],
        })

    def test_todos_waiting_on_someone_else_are_in_neither_column(self):
        s = state({"a": project(todos=[todo("等平台审核", "external", blocking=True), todo("等客服答复", "external")])})
        self.assertEqual(s["doNow"], {"you": [], "agent": []})

    def test_only_active_projects_are_listed(self):
        s = state({status: project(status=status, todos=["别做", todo("也别做", "agent")]) for status in ("paused", "idea", "done", "dropped")})
        self.assertEqual(s["doNow"], {"you": [], "agent": []})


class ActiveOrderTest(unittest.TestCase):
    """进行中项目的先后由用户手动排，存在设置的 activeOrder 里；排第一的是焦点。"""
    def test_do_now_and_blockers_follow_the_manual_order_of_active_projects(self):
        projects = {x: project(todos=[todo(f"{x} 你办", blocking=True), todo(f"{x} agent 办", "agent")]) for x in "abc"}
        s = state(projects, activeOrder=["c", "a"], activeLimit=9)
        self.assertEqual(s["activeOrder"], ["c", "a", "b"])  # 不在列表里的排在后面
        self.assertEqual([f["project"] for f in s["doNow"]["you"]], ["c", "a", "b"])
        self.assertEqual([f["project"] for f in s["doNow"]["agent"]], ["c", "a", "b"])
        self.assertEqual([f["project"] for f in s["blockers"]["you"]], ["c", "a", "b"])

    def test_listed_projects_that_are_not_active_or_no_longer_exist_are_ignored(self):
        s = state({"a": project(), "p": project(status="paused"), "b": project()}, activeOrder=["gone", "p", "b", "b"])
        self.assertEqual(s["activeOrder"], ["b", "a"])
        self.assertEqual([f["project"] for f in s["doNow"]["you"]], ["b", "a"])

    def test_without_a_manual_order_active_projects_keep_the_order_of_the_project_file(self):
        s = state({"a": project(), "i": project(status="idea"), "b": project()})
        self.assertEqual(s["activeOrder"], ["a", "b"])


class BlockersTest(unittest.TestCase):
    def test_open_blocking_todos_of_active_projects_grouped_by_who_they_wait_on(self):
        s = state({
            "a": project(todos=[todo("等平台审核", "external", blocking=True), todo("签协议", blocking=True), "定价",
                                todo("修登录", "agent", blocking=True), todo("拍照", blocking=True, done=True)]),
            "b": project(todos=[todo("比较地图服务", "claude", blocking=True), todo("选字体", blocking=False)]),
            "c": project(todos=["写文案"]),
            "paused": project(status="paused", todos=[todo("等接口定稿", "external", blocking=True)]),
        }, activeLimit=9)
        self.assertEqual(list(s["blockers"]), ["you", "agent", "external"])  # 等你的排最前
        self.assertEqual(s["blockers"], {
            "you": [{"project": "a", "text": "签协议"}],
            "agent": [{"project": "a", "text": "修登录"}, {"project": "b", "text": "比较地图服务"}],
            "external": [{"project": "a", "text": "等平台审核"}],
        })
        self.assertEqual({pid: d["waitingOn"] for pid, d in s["derived"].items()},
                         {"a": ["you", "agent", "external"], "b": ["agent"], "c": [], "paused": []})

    def test_no_blockers_gives_three_empty_groups(self):
        self.assertEqual(state({"a": project()})["blockers"], {"you": [], "agent": [], "external": []})

    def test_a_blocked_project_still_counts_as_active_and_goes_over_the_limit(self):
        s = state({"a": project(todos=[todo("签协议", blocking=True)]), "b": project()}, [event("a", 0), event("b", 0)], activeLimit=1)
        self.assertEqual(s["activeCount"], 2)
        self.assertEqual(s["needsReview"], [{"project": "a", "reasons": ["overLimit"]}, {"project": "b", "reasons": ["overLimit"]}])

    def test_at_a_glance_counts_only_open_todos_of_active_projects(self):
        s = state({
            "a": project(todos=["定价", todo("签协议", blocking=True), todo("拍照", done=True), todo("写文案", "agent"), todo("等平台审核", "external", blocking=True)]),
            "b": project(todos=[todo("比较地图服务", "claude", blocking=True)]),
            "paused": project(status="paused", todos=["别算", todo("也别算", "agent", blocking=True)]),
            "idea": project(status="idea", todos=[todo("更别算", blocking=True)]),
        })
        self.assertEqual(s["kpi"], {"you": 2, "agent": 2, "blockers": 3})


class CardFieldsTest(unittest.TestCase):
    def test_stage_is_first_open_milestone_or_none(self):
        s = state({"a": project(milestones=[{"name": "一", "done": True}, {"name": "二", "done": False}, {"name": "三", "done": False}]),
                   "b": project(milestones=[{"name": "一", "done": True}]), "c": project()})
        self.assertEqual([s["derived"][x]["stage"] for x in "abc"], ["二", None, None])

    def test_latest_event_by_time_then_file_order(self):
        events = [event("a", 1, text="新"), event("a", 3, text="旧"), event("b", 2, text="先写"), event("b", 2, text="后写")]
        s = state({"a": project(), "b": project(), "c": project()}, events)
        self.assertEqual(s["derived"]["a"]["latestEvent"]["text"], "新")
        self.assertEqual(s["derived"]["b"]["latestEvent"]["text"], "后写")
        self.assertIsNone(s["derived"]["c"]["latestEvent"])


if __name__ == "__main__":
    unittest.main()
