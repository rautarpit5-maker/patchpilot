import unittest

from pricing import apply_discount


class TestPricing(unittest.TestCase):
    def test_inclusive_five_tier(self):
        self.assertEqual(apply_discount(100.0, 5), 95.0)

    def test_inclusive_ten_tier(self):
        self.assertEqual(apply_discount(200.0, 10), 170.0)

    def test_stacked_clamp_at_zero(self):
        self.assertEqual(apply_discount(100.0, 10, promo_pct=0.95), 0.0)

    def test_negative_subtotal(self):
        with self.assertRaises(ValueError):
            apply_discount(-1.0, 2)


if __name__ == "__main__":
    unittest.main()
