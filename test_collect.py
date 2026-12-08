"""运行：python -m unittest test_collect"""
import os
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

    def test_many_repos_keep_their_order_and_the_first_worktree_counts_commits(self):
        """多个仓库同时扫描时，结果仍按找到的顺序排，同组 worktree 仍由排在前面的那个计提交数。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            names = [f"r{i:02}" for i in range(20)]
            for n in names:
                (root / n).mkdir()
                sh(root / n, "init", "-q")
                sh(root / n, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", n)
            sh(root / "r00", "worktree", "add", "-q", str(root / "r00-wt"), "-b", "wt")

            repos = collect.collect([root])

            self.assertEqual([r["name"] for r in repos], ["r00", "r00-wt", *names[1:]])
            self.assertEqual([sum(r["daily"]) for r in repos], [1, 0, *[1] * 19])
            self.assertEqual([r["lastSubject"] for r in repos], ["r00", "r00", *names[1:]])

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


def commit(repo, msg="c"):
    sh(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", msg)


def new_repo(path, commits=1):
    path.mkdir(parents=True)
    sh(path, "init", "-q")
    for i in range(commits):
        commit(path, str(i))
    return path


class LinkTest(unittest.TestCase):
    """项目按关联路径归属扫描到的仓库和普通文件夹（docs/adr/0003）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def link(self, projects, owners=()):
        return collect.link(projects, collect.collect([self.root]), list(owners))

    def test_project_numbers_are_the_sum_of_its_repos(self):
        web, api = new_repo(self.root / "web", 2), new_repo(self.root / "api", 3)
        (web / "a.txt").write_text("x", encoding="utf-8")
        (api / "b.txt").write_text("x", encoding="utf-8")
        (api / "c.txt").write_text("x", encoding="utf-8")

        stats = self.link({"shop": {"paths": [str(web), str(api)]}})["projectStats"]["shop"]

        self.assertEqual(sum(stats["daily"]), 5)
        self.assertEqual(stats["dirty"], 3)
        self.assertIsNone(stats["ahead"])  # 都没有远端
        self.assertEqual(stats["last"], collect.datetime.date.today().isoformat())

    def test_linking_one_worktree_claims_the_whole_group_without_double_counting(self):
        app = new_repo(self.root / "app", 2)
        sh(app, "worktree", "add", "-q", str(self.root / "app-wt"), "-b", "wt")

        groups = self.link({"app": {"paths": [str(self.root / "app-wt")]}})

        self.assertEqual(sum(groups["projectStats"]["app"]["daily"]), 2)
        self.assertEqual(len(groups["projectStats"]["app"]["repos"]), 2)
        self.assertEqual({r["name"]: r["projects"] for r in groups["repos"]}, {"app": ["app"], "app-wt": ["app"]})
        self.assertEqual(groups["unassigned"], [])

    def test_unpushed_commits_of_a_worktree_group_are_counted_once(self):
        origin = self.root / "origin.git"
        sh(self.root, "init", "-q", "--bare", str(origin))
        app = new_repo(self.root / "app", 1)
        sh(app, "remote", "add", "origin", str(origin))
        sh(app, "push", "-q", "origin", "HEAD")
        commit(app, "local 1")
        commit(app, "local 2")
        sh(app, "worktree", "add", "-q", str(self.root / "app-wt"), "-b", "wt")

        stats = self.link({"p": {"paths": [str(app)]}})["projectStats"]["p"]

        self.assertEqual(stats["ahead"], 2)

    def test_plain_folder_gives_last_activity_from_file_times(self):
        notes = self.root / "notes"
        (notes / "sub").mkdir(parents=True)
        for name, day in (("a.md", "2026-01-02"), ("sub/b.md", "2026-03-04")):
            (notes / name).write_text("x", encoding="utf-8")
            t = collect.datetime.datetime.fromisoformat(day + "T12:00").timestamp()
            os.utime(notes / name, (t, t))

        stats = self.link({"book": {"paths": [str(notes)]}})["projectStats"]["book"]

        self.assertEqual(stats, {"repos": [], "folders": [str(notes)], "daily": None, "dirty": None, "ahead": None, "last": "2026-03-04"})

    def test_project_without_paths_has_empty_numbers(self):
        new_repo(self.root / "web")

        stats = self.link({"idea": {"paths": []}})["projectStats"]["idea"]

        self.assertEqual(stats, {"repos": [], "folders": [], "daily": None, "dirty": None, "ahead": None, "last": None})

    def test_unlinked_own_repos_are_unassigned_and_others_repos_stay_separate(self):
        new_repo(self.root / "mine")
        new_repo(self.root / "loose")
        lib = new_repo(self.root / "lib")
        sh(lib, "remote", "add", "origin", "https://github.com/someone/lib.git")

        groups = self.link({"p": {"paths": [str(self.root / "mine"), str(lib)]}}, owners=["me"])

        self.assertEqual([r["name"] for r in groups["unassigned"]], ["loose"])
        self.assertEqual([r["name"] for r in groups["others"]], ["lib"])
        self.assertEqual(sum(groups["projectStats"]["p"]["daily"]), 1)  # 别人的仓库即使被关联也不计入

    def test_repo_groups_merge_worktrees_and_mark_others(self):
        """collect.py --repos 给 agent 的事实：一组 worktree 一条，提交只算一次，别人的仓库标出来。"""
        app = new_repo(self.root / "app", 2)
        sh(app, "worktree", "add", "-q", str(self.root / "app-wt"), "-b", "wt")
        new_repo(self.root / "loose")
        lib = new_repo(self.root / "lib")
        sh(lib, "remote", "add", "origin", "https://github.com/someone/lib.git")

        groups = collect.repo_groups(self.link({"p": {"paths": [str(app)]}}, owners=["me"]))

        by_name = {g["name"]: g for g in groups}
        self.assertEqual(set(by_name), {"app", "loose", "lib"})
        self.assertEqual([pathlib.Path(x).name for x in by_name["app"]["paths"]], ["app", "app-wt"])
        self.assertEqual(by_name["app"]["commits30"], 2)
        self.assertEqual(by_name["app"]["projects"], ["p"])
        self.assertEqual((by_name["loose"]["mine"], by_name["loose"]["projects"]), (True, []))
        self.assertEqual((by_name["lib"]["mine"], by_name["lib"]["owner"]), (False, "someone"))
        self.assertEqual(by_name["app"]["last"], collect.datetime.date.today().isoformat())

    def test_repo_groups_put_the_main_worktree_first_even_when_another_is_newer(self):
        """agent 只关联 paths[0]：它得是主 worktree，临时的 feature worktree 删掉后项目还认得这个仓库。"""
        app = self.root / "app"
        app.mkdir()
        sh(app, "init", "-q")
        old = {**os.environ, "GIT_COMMITTER_DATE": "2026-01-01T12:00:00", "GIT_AUTHOR_DATE": "2026-01-01T12:00:00"}
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "old"], cwd=app, env=old, check=True)
        sh(app, "worktree", "add", "-q", str(self.root / "a-feature"), "-b", "feat")
        commit(self.root / "a-feature", "today")

        [group] = collect.repo_groups(self.link({}))

        self.assertEqual(group["name"], "app")
        self.assertEqual([pathlib.Path(x).name for x in group["paths"]], ["app", "a-feature"])
        self.assertEqual(group["last"], collect.datetime.date.today().isoformat())


if __name__ == "__main__":
    unittest.main()
