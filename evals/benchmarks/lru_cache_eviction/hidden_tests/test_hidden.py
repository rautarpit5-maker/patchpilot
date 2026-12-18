import unittest

from cache import LRUCache


class TestLRUCacheHidden(unittest.TestCase):
    def test_zero_capacity_safe(self):
        cache = LRUCache(0)
        cache.put("x", 1)
        self.assertIsNone(cache.get("x"))

    def test_capacity_one_eviction(self):
        cache = LRUCache(1)
        cache.put("a", 1)
        cache.put("b", 2)
        self.assertIsNone(cache.get("a"))
        self.assertEqual(cache.get("b"), 2)

    def test_repeated_get_preserves_order(self):
        cache = LRUCache(3)
        cache.put(1, "one")
        cache.put(2, "two")
        cache.put(3, "three")
        cache.get(1)
        cache.get(2)
        cache.put(4, "four")
        self.assertIsNone(cache.get(3))
        self.assertEqual(cache.get(1), "one")
        self.assertEqual(cache.get(2), "two")
        self.assertEqual(cache.get(4), "four")


if __name__ == "__main__":
    unittest.main()
