"""文案表和更新记录的完整性。运行：python -m unittest test_strings"""
import json
import pathlib
import re
import unittest

import collect

HERE = pathlib.Path(__file__).parent


class StringTableTest(unittest.TestCase):
    def setUp(self):
        self.table = json.loads((HERE / "strings.json").read_text(encoding="utf-8"))

    def test_three_languages_with_identical_keys_and_no_empty_strings(self):
        self.assertEqual(set(self.table), {"en", "zh-CN", "zh-TW"})
        keys = set(self.table["en"])
        for lang, strings in self.table.items():
            self.assertEqual(set(strings), keys, lang)
            self.assertEqual([k for k, v in strings.items() if not isinstance(v, str) or not v.strip()], [], lang)

    def test_every_key_the_page_uses_is_in_the_table(self):
        used = set(re.findall(r"\bt\('([^']+)'", (HERE / "template.html").read_text(encoding="utf-8")))
        self.assertTrue(used)
        self.assertEqual(used - set(self.table["en"]), set())

    def test_keys_built_from_data_are_in_the_table(self):
        """页面用 status.<状态> 和 error.<错误代码> 拼键名，上面的扫描看不到。"""
        serve_py = (HERE / "serve.py").read_text(encoding="utf-8")
        codes = set(re.findall(r'ActionError\("(\w+)"', serve_py)) | {"tooLarge", "dataError"}
        events = re.search(r"const EVENT = Object\.fromEntries\(\[(.*?)\]\.map", (HERE / "template.html").read_text(encoding="utf-8"), re.S)
        keys = ({f"status.{s}" for s in collect.STATUSES} | {f"error.{c}" for c in codes} | {"language.name"}
                | {f"event.{e}" for e in re.findall(r"'(\w+)'", events.group(1))})
        self.assertEqual(keys - set(self.table["en"]), set())
        self.assertEqual(collect.LANGUAGES, tuple(self.table))


class ChangelogTest(unittest.TestCase):
    def setUp(self):
        self.log = json.loads((HERE / "changelog.json").read_text(encoding="utf-8"))

    def test_three_languages_list_the_same_versions_newest_first_starting_at_the_current_one(self):
        self.assertEqual(set(self.log), {"en", "zh-CN", "zh-TW"})
        versions = [e["version"] for e in self.log["en"]]
        self.assertEqual(versions[0], collect.VERSION)
        self.assertIn("0.1.0", versions)
        self.assertEqual(versions, sorted(versions, key=collect.version_tuple, reverse=True))
        for lang, entries in self.log.items():
            self.assertEqual([e["version"] for e in entries], versions, lang)
            for e in entries:
                self.assertTrue(e["changes"] and all(isinstance(c, str) and c.strip() for c in e["changes"]), (lang, e["version"]))

    def test_generated_page_embeds_the_changelog_so_it_works_offline(self):
        page = collect.render({"settings": {}})
        self.assertNotIn("/*CHANGELOG*/null", page)
        for entries in self.log.values():
            self.assertIn(json.dumps(entries[-1]["changes"][0], ensure_ascii=False), page)


if __name__ == "__main__":
    unittest.main()
