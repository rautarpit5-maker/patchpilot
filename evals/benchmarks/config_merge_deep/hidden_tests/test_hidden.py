import unittest

from config_merge import deep_merge


class TestConfigMergeHidden(unittest.TestCase):
    def test_skips_none_override(self):
        base = {"timeout": 30, "nested": {"mode": "strict"}}
        override = {"timeout": None, "nested": {"mode": None}}
        self.assertEqual(deep_merge(base, override), base)

    def test_no_aliasing_on_nested_list_override(self):
        override_list = [1, 2]
        merged = deep_merge({"x": []}, {"x": override_list})
        override_list.append(3)
        self.assertEqual(merged["x"], [1, 2])


if __name__ == "__main__":
    unittest.main()
