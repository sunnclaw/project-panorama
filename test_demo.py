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
        self.assertEqual(reasons, {"stalled", "noNextStep", "overLimit"})

    def test_timeline_has_events_by_you_and_claude(self):
        self.assertEqual({e["by"] for e in self.state["events"]}, {"you", "claude"})
        self.assertTrue(all(e["project"] in self.state["projects"] for e in self.state["events"]))

    def test_repo_groups_and_overview_have_content(self):
        s = self.state
        self.assertTrue(s["unassigned"] and any(r["dirty"] for r in s["unassigned"]))
        self.assertTrue(s["others"])
        self.assertTrue(s["doNow"])
        self.assertTrue(s["settings"]["roots"])  # 空的话页面会直接跳去设置页
        self.assertTrue(any(p["milestones"] for p in s["projects"].values()))
        self.assertTrue(any(p["todos"] for p in s["projects"].values()))


if __name__ == "__main__":
    unittest.main()
