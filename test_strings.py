"""运行：python -m unittest test_strings"""
import json
import pathlib
import re
import unittest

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


if __name__ == "__main__":
    unittest.main()
