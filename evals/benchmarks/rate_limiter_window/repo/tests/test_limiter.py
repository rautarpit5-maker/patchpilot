import unittest

from limiter import SlidingWindowRateLimiter


class TestRateLimiter(unittest.TestCase):
    def test_enforces_exact_max_requests(self):
        rl = SlidingWindowRateLimiter(max_requests=2, window_sec=10.0)
        self.assertTrue(rl.allow("u1", 0.0))
        self.assertTrue(rl.allow("u1", 1.0))
        self.assertFalse(rl.allow("u1", 2.0))

    def test_evicts_at_exact_boundary(self):
        rl = SlidingWindowRateLimiter(max_requests=1, window_sec=5.0)
        self.assertTrue(rl.allow("u1", 10.0))
        self.assertFalse(rl.allow("u1", 14.9))
        self.assertTrue(rl.allow("u1", 15.0))


if __name__ == "__main__":
    unittest.main()
