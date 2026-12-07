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


def project(status="active", next_step="写下一步", paths=(), milestones=()):
    return {**collect.DEFAULT_PROJECT, "title": "x", "status": status, "nextStep": next_step, "paths": list(paths), "milestones": list(milestones)}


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
    def test_reasons_stalled_and_no_next_step(self):
        s = state({
            "ok": project(),
            "quiet": project(next_step=""),
            "blank": project(next_step="  "),
            "idle": project(next_step=""),  # 停滞
            "idea": project(status="idea", next_step=""),
        }, [event("ok", 0), event("quiet", 0), event("blank", 0), event("idea", 30)], activeLimit=5)
        self.assertEqual(s["needsReview"], [
            {"project": "quiet", "reasons": ["noNextStep"]},
            {"project": "blank", "reasons": ["noNextStep"]},
            {"project": "idle", "reasons": ["stalled", "noNextStep"]},
        ])

    def test_exactly_at_the_limit_is_not_over(self):
        s = state({"a": project(), "b": project(), "c": project(status="paused")}, [event("a", 0), event("b", 0)], activeLimit=2)
        self.assertEqual(s["needsReview"], [])
        self.assertEqual(s["activeCount"], 2)
        self.assertFalse(s["derived"]["a"]["overLimit"])

    def test_over_the_limit_lists_every_active_project(self):
        s = state({"a": project(), "b": project(), "c": project(status="paused"), "d": project(next_step="")},
                  [event(x, 0) for x in "abcd"], activeLimit=2)
        self.assertEqual(s["activeCount"], 3)
        self.assertEqual(s["needsReview"], [
            {"project": "a", "reasons": ["overLimit"]},
            {"project": "b", "reasons": ["overLimit"]},
            {"project": "d", "reasons": ["noNextStep", "overLimit"]},
        ])
        self.assertEqual([pid for pid, d in s["derived"].items() if d["overLimit"]], ["a", "b", "d"])


class DoNowTest(unittest.TestCase):
    def test_is_every_non_empty_next_step_of_active_projects(self):
        s = state({"a": project(next_step="定价"), "b": project(next_step=""), "c": project(status="paused", next_step="别做"),
                   "d": project(next_step="写文案")})
        self.assertEqual(s["doNow"], [{"project": "a", "nextStep": "定价"}, {"project": "d", "nextStep": "写文案"}])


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
