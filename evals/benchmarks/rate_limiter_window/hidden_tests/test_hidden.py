import unittest

from limiter import SlidingWindowRateLimiter


class TestRateLimiterHidden(unittest.TestCase):
    def test_isolated_keys(self):
        rl = SlidingWindowRateLimiter(max_requests=1, window_sec=10.0)
        self.assertTrue(rl.allow("a", 0.0))
        self.assertTrue(rl.allow("b", 0.0))
        self.assertFalse(rl.allow("a", 5.0))
        self.assertFalse(rl.allow("b", 5.0))

    def test_rejected_request_does_not_extend_window(self):
        rl = SlidingWindowRateLimiter(max_requests=1, window_sec=5.0)
        self.assertTrue(rl.allow("a", 0.0))
        self.assertFalse(rl.allow("a", 3.0))
        self.assertTrue(rl.allow("a", 5.0))


if __name__ == "__main__":
    unittest.main()
