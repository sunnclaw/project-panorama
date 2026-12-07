"""运行：python -m unittest test_collect"""
import pathlib
import subprocess
import tempfile
import unittest

import collect


def sh(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


class ScanTest(unittest.TestCase):
    def test_finds_nested_repos_and_worktrees_without_double_counting(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            main = root / "app"
            main.mkdir()
            sh(main, "init", "-q")
            sh(main, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "一")
            sh(main, "worktree", "add", "-q", str(root / "app-wt"), "-b", "wt")
            (root / "group" / "inner").mkdir(parents=True)
            sh(root / "group" / "inner", "init", "-q")
            (root / "a" / "b" / "too-deep").mkdir(parents=True)
            sh(root / "a" / "b" / "too-deep", "init", "-q")
            (root / "node_modules" / "pkg").mkdir(parents=True)
            sh(root / "node_modules" / "pkg", "init", "-q")

            repos = {r["name"]: r for r in collect.collect([root])}

            self.assertEqual(set(repos), {"app", "app-wt", "inner"})
            self.assertEqual(sum(repos["app"]["daily"]) + sum(repos["app-wt"]["daily"]), 1)

    def test_remote_owner(self):
        self.assertEqual(collect.remote_owner("https://github.com/sunnclaw/cat.git"), "sunnclaw")
        self.assertEqual(collect.remote_owner("git@github.com:DIYgod/pinky.git"), "DIYgod")
        self.assertEqual(collect.remote_owner("https://token@gitee.com/team/x"), "team")
        self.assertIsNone(collect.remote_owner("D:/Dev/fanvue"))
        self.assertIsNone(collect.remote_owner(""))

    def test_split_by_owner(self):
        repos = [{"name": "a", "owner": "SunnClaw"}, {"name": "b", "owner": None}, {"name": "c", "owner": "oraios"}]
        mine, others = collect.split_by_owner(repos, ["sunnclaw"])
        self.assertEqual([r["name"] for r in mine], ["a", "b"])
        self.assertEqual([r["name"] for r in others], ["c"])
        self.assertEqual(collect.split_by_owner(repos, []), (repos, []))


if __name__ == "__main__":
    unittest.main()
