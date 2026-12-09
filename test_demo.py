"""演示模式的测试：页面上每个模块都有内容，而且不读用户的数据文件夹、不扫描任何真实仓库。"""
import unittest
from unittest import mock

import collect


def boom(*args, **kwargs):
    raise AssertionError("演示模式不该读真实的数据或仓库")


class DemoTest(unittest.TestCase):
    def setUp(self):
        # 读数据文件夹、扫描仓库、遍历普通文件夹、调 git，任何一个被调用都算失败
        with mock.patch.multiple(collect, load_data=boom, init_data=boom, scan_roots=boom, collect=boom, folder_last=boom, git=boom):
            self.state = collect.demo_state()

    def test_board_shows_all_five_statuses(self):
        self.assertEqual({p["status"] for p in self.state["projects"].values()}, set(collect.STATUSES))

    def test_needs_review_has_every_reason(self):
        reasons = {r for item in self.state["needsReview"] for r in item["reasons"]}
        self.assertEqual(reasons, {"stalled", "noTodos", "overLimit"})

    def test_timeline_has_events_by_you_and_agent(self):
        self.assertEqual({e["by"] for e in self.state["events"]}, {"you", "agent"})
        self.assertTrue(all(e["project"] in self.state["projects"] for e in self.state["events"]))

    def test_briefing_is_dated_today_and_opens_with_the_focus(self):
        b = self.state["briefing"]
        self.assertEqual(b["date"], collect.datetime.date.today().isoformat())
        focus = self.state["projects"][self.state["activeOrder"][0]]["title"]
        self.assertIn(focus, b["text"].split("\n")[0])  # 简报第一段是焦点项目，见 docs/daily-briefing-prompt.md

    def test_repo_groups_and_overview_have_content(self):
        s = self.state
        self.assertTrue(s["unassigned"] and any(r["dirty"] for r in s["unassigned"]))
        self.assertTrue(s["others"])
        self.assertTrue(s["doNow"]["you"] and s["doNow"]["agent"])  # “现在最该做的”两栏都有内容
        self.assertTrue(all(s["blockers"].values()), s["blockers"])  # “卡点”三组都有内容
        self.assertTrue(any(d["waitingOn"] for d in s["derived"].values()))
        todos = [t for p in s["projects"].values() for t in p["todos"]]
        self.assertTrue(any(t["who"] == "external" and not t.get("blocking") for t in todos))  # 等外部、但不挡路的事也有
        self.assertTrue(any(p["status"] == "paused" and any(t.get("blocking") for t in p["todos"]) for p in s["projects"].values()))  # 暂停项目的不进模块
        self.assertFalse(any("nextStep" in p or "blockers" in p for p in s["projects"].values()))
        self.assertTrue(s["settings"]["roots"])  # 空的话页面会直接跳去设置页
        self.assertTrue(any(p["milestones"] for p in s["projects"].values()))
        self.assertTrue(any(p["todos"] for p in s["projects"].values()))


if __name__ == "__main__":
    unittest.main()
