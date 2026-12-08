"""数据文件夹的测试：首次创建、从旧 notes.json 导入、不重复导入、读取事件。全部用临时文件夹，不碰真实数据。"""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

import collect

HERE = pathlib.Path(__file__).parent


class DataFolderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.data = self.tmp / "data"
        self.legacy = self.tmp / "code" / "notes.json"  # 不存在，除非测试自己写

    def test_first_run_creates_data_folder_with_default_settings(self):
        imported = collect.init_data(self.data, self.legacy)
        self.assertFalse(imported)
        settings, projects, events = collect.load_data(self.data)
        self.assertEqual(settings["activeLimit"], 3)
        self.assertEqual(settings["stalledDays"], 14)
        self.assertTrue(settings["autoCheckUpdates"])
        self.assertEqual(settings["roots"], [])  # 没有扫描的文件夹：页面直接打开设置页，引导先填文件夹
        self.assertEqual(projects, {})
        self.assertEqual(events, [])
        self.assertTrue((self.data / "events.jsonl").exists())

    def test_state_carries_the_latest_briefing(self):
        collect.init_data(self.data, self.legacy)
        self.assertIsNone(collect.load_state(self.data, repos=[])["briefing"])
        (self.data / "briefings").mkdir()
        (self.data / "briefings" / "2026-12-06.md").write_text("旧的", encoding="utf-8")
        (self.data / "briefings" / "2026-12-07.md").write_text("# 今天\n先做定价", encoding="utf-8")
        (self.data / "briefings" / "notes.md").write_text("不是简报", encoding="utf-8")
        self.assertEqual(collect.load_state(self.data, repos=[])["briefing"], {"date": "2026-12-07", "text": "# 今天\n先做定价"})
        (self.data / "briefings" / "2026-12-08.md").write_bytes("焦点".encode("gbk"))  # agent 存错了编码：看板照样能打开
        self.assertEqual(collect.load_state(self.data, repos=[])["briefing"]["date"], "2026-12-08")

    def test_event_appended_by_hand_is_read_back(self):
        collect.init_data(self.data, self.legacy)
        event = {"project": "moss", "at": "2026-12-07T09:30:00", "by": "claude", "type": "decision", "text": "先做移动端"}
        with open(self.data / "events.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")
            f.write("{写了一半\n")  # 坏行跳过，不影响其他事件
        self.assertEqual(collect.load_data(self.data)[2], [event])

    def test_event_line_not_utf8_is_skipped(self):
        collect.init_data(self.data, self.legacy)
        event = {"project": "moss", "text": "中"}
        with open(self.data / "events.jsonl", "wb") as f:
            f.write('{"project":"x","text":"中"}\n'.encode("gbk"))  # PowerShell 5.1 Add-Content 默认按 GBK 写
            f.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
        self.assertEqual(collect.load_data(self.data)[2], [event])

    def test_event_file_with_bom_keeps_first_event(self):
        collect.init_data(self.data, self.legacy)
        event = {"project": "moss", "text": "先做移动端"}
        (self.data / "events.jsonl").write_text(json.dumps(event, ensure_ascii=False) + "\n", encoding="utf-8-sig")
        self.assertEqual(collect.load_data(self.data)[2], [event])

    def test_event_line_that_is_not_an_object_is_skipped(self):
        collect.init_data(self.data, self.legacy)
        event = {"project": "moss", "text": "先做移动端"}
        (self.data / "events.jsonl").write_text('[1,2]\n"x"\n123\n' + json.dumps(event, ensure_ascii=False) + "\n", encoding="utf-8")
        self.assertEqual(collect.load_data(self.data)[2], [event])

    def test_event_whose_project_is_not_a_string_is_skipped(self):
        collect.init_data(self.data, self.legacy)
        event = {"project": "moss", "text": "先做移动端"}
        bad = '{"project": ["a"], "at": "2026-12-01T00:00:00"}\n{"project": {"x": 1}}\n{"project": 1}\n{"text": "no project"}\n'
        (self.data / "events.jsonl").write_text(bad + json.dumps(event, ensure_ascii=False) + "\n", encoding="utf-8")
        self.assertEqual(collect.load_data(self.data)[2], [event])

    def write_projects(self, projects):
        collect.init_data(self.data, self.legacy)
        text = json.dumps(projects, ensure_ascii=False, indent=2) + "\n"
        (self.data / "projects.json").write_text(text, encoding="utf-8")
        return text

    def backups(self):
        return sorted(self.data.glob("projects.backup-*.json"))

    def saved(self):
        return json.loads((self.data / "projects.json").read_text(encoding="utf-8"))

    def test_old_next_step_becomes_the_first_todo_and_the_old_file_is_backed_up(self):
        old = self.write_projects({
            "a": {"status": "active", "nextStep": " 定价 ", "todos": [{"text": "写文案", "who": "agent", "done": False}]},
            "b": {"status": "idea", "nextStep": ""},
            "c": {"status": "idea", "nextStep": None},
            "d": {"status": "active", "nextStep": "拍照"},
        })
        projects = collect.load_data(self.data)[1]
        self.assertEqual(projects["a"]["todos"], [{"text": "定价", "who": "you", "done": False}, {"text": "写文案", "who": "agent", "done": False}])
        self.assertEqual(projects["d"]["todos"], [{"text": "拍照", "who": "you", "done": False}])
        self.assertEqual((projects["b"]["todos"], projects["c"]["todos"]), ([], []))
        self.assertFalse(any("nextStep" in p for p in projects.values()))
        self.assertEqual(self.saved(), projects)  # 写回去的就是读到的
        [backup] = self.backups()
        self.assertEqual(backup.read_text(encoding="utf-8"), old)

    def test_old_next_step_equal_to_a_todo_moves_that_todo_to_the_front(self):
        self.write_projects({"a": {"nextStep": "定价", "todos": [
            {"text": "定价", "who": "you", "done": True},  # 做完的那条不算，留在原地
            {"text": "写文案", "who": "you", "done": False},
            {"text": "定价", "who": "agent", "done": False},
        ]}})
        self.assertEqual(collect.load_data(self.data)[1]["a"]["todos"], [
            {"text": "定价", "who": "agent", "done": False},
            {"text": "定价", "who": "you", "done": True},
            {"text": "写文案", "who": "you", "done": False},
        ])

    def test_old_blockers_become_blocking_todos_after_the_existing_ones(self):
        old = self.write_projects({
            "a": {"status": "active", "nextStep": "定价", "blockers": ["等设计稿", " ", "写文案", "等设计稿"], "todos": [
                {"text": "写文案", "who": "agent", "done": False},
                {"text": "等设计稿", "who": "you", "done": True},  # 做完的那条不算，卡点还在就另加一条
            ]},
            "b": {"status": "idea", "blockers": []},
            "c": {"status": "idea", "blockers": None},
        })
        projects = collect.load_data(self.data)[1]
        self.assertEqual(projects["a"]["todos"], [
            {"text": "定价", "who": "you", "done": False},
            {"text": "写文案", "who": "agent", "done": False, "blocking": True},  # 文字相同：不多出一条，只加上挡路标记
            {"text": "等设计稿", "who": "you", "done": True},
            {"text": "等设计稿", "who": "you", "done": False, "blocking": True},
        ])
        self.assertEqual((projects["b"]["todos"], projects["c"]["todos"]), ([], []))
        self.assertFalse(any("blockers" in p or "nextStep" in p for p in projects.values()))
        self.assertEqual(self.saved(), projects)
        [backup] = self.backups()  # 下一步和卡点在同一次升级里转换，只留一份备份
        self.assertEqual(backup.read_text(encoding="utf-8"), old)
        self.assertEqual(collect.load_data(self.data)[1], projects)  # 再读一次不再动
        self.assertEqual(len(self.backups()), 1)

    def test_blockers_not_a_list_of_strings_are_rejected_and_nothing_is_written(self):
        for bad in ("等设计稿", [1], {"text": "x"}):
            with self.subTest(blockers=bad):
                text = self.write_projects({"a": {"blockers": bad}})
                with self.assertRaisesRegex(ValueError, "项目 a 的 blockers"):
                    collect.load_data(self.data)
                self.assertEqual((self.data / "projects.json").read_text(encoding="utf-8"), text)
                self.assertEqual(self.backups(), [])

    def test_who_and_blocking_are_checked(self):
        collect.init_data(self.data, self.legacy)
        good = [{"text": "等平台审核", "who": "external", "done": False, "blocking": True}, {"text": "x", "who": "you", "done": False, "blocking": False}]
        (self.data / "projects.json").write_text(json.dumps({"a": {"todos": good}}), encoding="utf-8")
        self.assertEqual(collect.load_data(self.data)[1]["a"]["todos"], good)
        for bad in ({"who": "外部"}, {"who": "someone"}, {"blocking": "yes"}, {"blocking": 1}):
            with self.subTest(bad):
                (self.data / "projects.json").write_text(json.dumps({"a": {"todos": [{"text": "x", "who": "you", "done": False, **bad}]}}), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "项目 a 的 todos.*external.*blocking"):
                    collect.load_data(self.data)

    def test_data_already_in_the_new_format_is_left_alone(self):
        text = self.write_projects({"a": {"status": "active", "todos": [{"text": "定价", "who": "you", "done": False}]}})
        collect.load_data(self.data)
        self.assertEqual((self.data / "projects.json").read_text(encoding="utf-8"), text)
        self.assertEqual(self.backups(), [])

    def test_migrated_data_read_again_makes_no_second_backup(self):
        self.write_projects({"a": {"nextStep": "定价"}})
        first = collect.load_data(self.data)[1]
        text = (self.data / "projects.json").read_text(encoding="utf-8")
        self.assertEqual(collect.load_data(self.data)[1], first)
        self.assertEqual((self.data / "projects.json").read_text(encoding="utf-8"), text)
        self.assertEqual(len(self.backups()), 1)

    def test_a_second_migration_on_the_same_day_keeps_both_originals(self):
        first = self.write_projects({"a": {"nextStep": "定价"}})
        collect.load_data(self.data)
        [early] = self.backups()
        later = []
        for step in ("写文案", "拍照"):  # 比如 agent 又写回了旧格式；同一秒里两次也不能互相盖掉
            later.append(self.write_projects({"a": {"nextStep": step}}))
            collect.load_data(self.data)
        self.assertEqual(early.read_text(encoding="utf-8"), first)  # 最早的那份原样留着
        self.assertEqual(sorted(b.read_text(encoding="utf-8") for b in self.backups() if b != early), sorted(later))

    def test_next_step_not_a_string_is_rejected_and_nothing_is_written(self):
        for bad in (1, ["x"], {"text": "x"}):
            with self.subTest(nextStep=bad):
                text = self.write_projects({"a": {"nextStep": bad}})
                with self.assertRaisesRegex(ValueError, "nextStep"):
                    collect.load_data(self.data)
                self.assertEqual((self.data / "projects.json").read_text(encoding="utf-8"), text)
                self.assertEqual(self.backups(), [])

    def test_paths_not_a_list_of_strings_is_rejected(self):
        collect.init_data(self.data, self.legacy)
        for bad in ("D:/Dev/x", None, [1]):  # 字符串会被逐字符当路径，"/" 会走遍整个盘
            with self.subTest(paths=bad):
                (self.data / "projects.json").write_text(json.dumps({"b": {"paths": bad}}), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "paths"):
                    collect.load_data(self.data)

    def test_milestones_and_todos_of_the_wrong_shape_are_rejected(self):
        collect.init_data(self.data, self.legacy)
        for key, bad in [
            ("milestones", "定价"), ("milestones", ["定价"]), ("milestones", [{"name": 1, "done": False}]),
            ("milestones", [{"name": "定价", "done": "no"}]), ("milestones", [{"name": "定价"}]),
            ("todos", {"text": "x"}), ("todos", [{"text": None, "who": "you", "done": False}]),
            ("todos", [{"text": "x", "who": "你", "done": False}]), ("todos", [{"text": "x", "who": "claude", "done": 0}]),
        ]:
            with self.subTest(key=key, value=bad):
                (self.data / "projects.json").write_text(json.dumps({"a": {key: bad}}), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, f"项目 a 的 {key}"):
                    collect.load_data(self.data)
        good = {"milestones": [{"name": "定价", "done": True}], "todos": [{"text": "x", "who": "claude", "done": False}]}
        (self.data / "projects.json").write_text(json.dumps({"a": good}), encoding="utf-8")
        self.assertEqual({k: collect.load_data(self.data)[1]["a"][k] for k in good}, good)

    def test_roots_and_owners_must_be_lists_of_strings(self):
        collect.init_data(self.data, self.legacy)
        for key in ("roots", "owners"):
            for bad in ("D:/Dev", None, [1]):
                with self.subTest(key=key, value=bad):
                    (self.data / "settings.json").write_text(json.dumps({key: bad}), encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, key):
                        collect.load_data(self.data)

    def test_update_link_that_is_not_https_is_dropped_on_read(self):
        collect.init_data(self.data, self.legacy)
        for bad in ("javascript:alert(1)", "http://example.com/v.zip", 3):
            with self.subTest(zip=bad):
                check = {"at": "2026-12-07T09:30:00", "ok": True, "latest": "9.0.0", "notes": "", "zip": bad}
                (self.data / "settings.json").write_text(json.dumps({"lastUpdateCheck": check}), encoding="utf-8")
                self.assertEqual(collect.load_data(self.data)[0]["lastUpdateCheck"], {**check, "zip": None})

    def test_https_or_none(self):
        for value, expected in [("https://example.com/v.zip", "https://example.com/v.zip"), ("javascript:alert(1)", None),
                                ("http://example.com/v.zip", None), (None, None), (3, None), (["https://x"], None)]:
            with self.subTest(value=value):
                self.assertEqual(collect.https_or_none(value), expected)

    def test_limit_and_stalled_days_must_be_non_negative_integers(self):
        collect.init_data(self.data, self.legacy)
        for key in ("activeLimit", "stalledDays"):
            for bad in ("14", None, -1, True, 2.5):
                with self.subTest(key=key, value=bad):
                    (self.data / "settings.json").write_text(json.dumps({key: bad}), encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, key):
                        collect.load_data(self.data)

    def test_stalled_days_too_large_is_rejected(self):
        collect.init_data(self.data, self.legacy)
        (self.data / "settings.json").write_text(json.dumps({"stalledDays": 800000}), encoding="utf-8")  # 再往前就越过公元 1 年
        with self.assertRaisesRegex(ValueError, "stalledDays"):
            collect.load_data(self.data)

    def test_write_atomic_does_not_share_a_fixed_temp_name(self):
        target = self.tmp / "projects.json"
        (self.tmp / "projects.json.tmp").mkdir()  # 另一个写入者占着固定的临时名
        collect.write_atomic(target, "{}\n")
        self.assertEqual(target.read_text(encoding="utf-8"), "{}\n")
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), ["projects.json", "projects.json.tmp"])

    def write_legacy(self):
        root = self.tmp / "code"
        subprocess.run(["git", "init", "-q", str(root / "tide-notes")], check=True)
        self.legacy.write_text(json.dumps({
            "updated": "2026-01-01", "roots": [str(root)], "owners": ["me"], "focus": ["定价"],
            "projects": {
                "tide-notes": {
                    "title": "Tide Notes", "tagline": "笔记", "status": "active", "stage": "上架准备",
                    "milestones": [{"name": "功能开发", "done": True}, {"name": "定价", "done": False}],
                    "blockers": ["定价没定"],
                    "todos": [{"who": "你", "text": "拍板价格"}, {"who": "Claude", "text": "写文案"}],
                },
                "moss": {"title": "Moss", "status": "paused", "stage": "暂停", "milestones": [], "blockers": [], "todos": []},
            },
        }, ensure_ascii=False), encoding="utf-8")
        return root

    def test_legacy_notes_are_imported_once_and_kept(self):
        root = self.write_legacy()
        self.assertTrue(collect.init_data(self.data, self.legacy))
        settings, projects, _ = collect.load_data(self.data)
        self.assertEqual(settings["roots"], [str(root)])
        self.assertEqual(settings["owners"], ["me"])
        self.assertEqual(settings["activeLimit"], 3)
        tide = projects["tide-notes"]
        self.assertEqual(tide["status"], "active")
        self.assertEqual(projects["moss"]["status"], "paused")
        self.assertEqual(tide["milestones"], [{"name": "功能开发", "done": True}, {"name": "定价", "done": False}])
        self.assertNotIn("blockers", tide)  # 旧卡点变成挡路的待办
        self.assertEqual(tide["todos"], [{"text": "拍板价格", "who": "you", "done": False}, {"text": "写文案", "who": "agent", "done": False},
                                         {"text": "定价没定", "who": "you", "done": False, "blocking": True}])
        self.assertEqual([pathlib.Path(p).expanduser() for p in tide["paths"]], [root / "tide-notes"])
        self.assertEqual(projects["moss"]["paths"], [])
        self.assertNotIn("stage", tide)
        self.assertNotIn("nextStep", tide)
        self.assertEqual(self.backups(), [])  # 导入出来的已经是新格式，不用再转
        self.assertNotIn("focus", json.loads((self.data / "projects.json").read_text(encoding="utf-8")))
        self.assertTrue(self.legacy.exists())

    def test_legacy_milestones_and_todos_with_loose_shapes_still_load(self):
        self.legacy.parent.mkdir(parents=True)
        self.legacy.write_text(json.dumps({"roots": [], "projects": {"a": {
            "milestones": [{"name": "x"}, {"name": "y", "done": 1}],  # v0.1 只看 m.done 真假，缺了也能用
            "todos": [{"text": 3, "who": "你"}, {"who": "claude", "done": 0}],
        }}}), encoding="utf-8")
        self.assertTrue(collect.init_data(self.data, self.legacy))
        a = collect.load_data(self.data)[1]["a"]
        self.assertEqual(a["milestones"], [{"name": "x", "done": False}, {"name": "y", "done": True}])
        self.assertEqual(a["todos"], [{"text": "3", "who": "you", "done": False}, {"text": "", "who": "agent", "done": False}])

    def test_second_run_does_not_import_again(self):
        self.write_legacy()
        collect.init_data(self.data, self.legacy)
        projects_file = self.data / "projects.json"
        before = projects_file.read_text(encoding="utf-8")
        self.legacy.write_text(json.dumps({"projects": {"other": {"status": "active"}}}), encoding="utf-8")
        self.assertFalse(collect.init_data(self.data, self.legacy))
        self.assertEqual(projects_file.read_text(encoding="utf-8"), before)


class CommandLineTest(unittest.TestCase):
    """在复制出来的代码文件夹里跑 collect.py，主目录指向临时文件夹，所以默认位置也是假的。"""

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.code, self.home = self.tmp / "code", self.tmp / "home"
        self.code.mkdir()
        self.home.mkdir()
        for name in ("collect.py", "template.html", "strings.json", "changelog.json"):
            shutil.copy(HERE / name, self.code)

    def run_collect(self, *args):
        env = {**os.environ, "HOME": str(self.home), "USERPROFILE": str(self.home), "PYTHONIOENCODING": "utf-8"}
        subprocess.run([sys.executable, str(self.code / "collect.py"), *args], check=True, env=env, capture_output=True)

    def test_data_option_is_used_and_default_location_untouched(self):
        data = self.tmp / "elsewhere"
        self.run_collect("--data", str(data))
        self.assertTrue((data / "settings.json").exists())
        self.assertTrue((data / "index.html").exists())
        self.assertFalse((self.home / ".project-panorama").exists())
        self.assertEqual(sorted(p.name for p in self.code.iterdir()), ["changelog.json", "collect.py", "strings.json", "template.html"])

    def test_default_location_and_events_reach_the_page(self):
        self.run_collect()
        data = self.home / ".project-panorama"
        with open(data / "events.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"project": "x", "at": "2026-12-07T09:30:00", "by": "claude", "type": "decision", "text": "手动追加的事件"}, ensure_ascii=False) + "\n")
        self.run_collect()
        self.assertIn("手动追加的事件", (data / "index.html").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
