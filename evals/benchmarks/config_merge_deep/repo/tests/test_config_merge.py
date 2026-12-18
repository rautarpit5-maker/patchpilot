import unittest

from config_merge import deep_merge


class TestConfigMerge(unittest.TestCase):
    def test_does_not_mutate_base(self):
        base = {"db": {"host": "localhost", "port": 5432}}
        override = {"db": {"port": 6432}}
        merged = deep_merge(base, override)
        self.assertEqual(merged["db"]["port"], 6432)
        self.assertEqual(base["db"]["port"], 5432)

    def test_preserves_falsy_overrides(self):
        base = {"retries": 3, "enabled": True, "prefix": "api", "tags": ["a"]}
        override = {"retries": 0, "enabled": False, "prefix": "", "tags": []}
        merged = deep_merge(base, override)
        self.assertEqual(merged, override)


if __name__ == "__main__":
    unittest.main()
