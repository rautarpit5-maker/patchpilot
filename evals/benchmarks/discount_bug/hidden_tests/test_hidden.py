import unittest

from pricing import apply_discount


class TestPricingHidden(unittest.TestCase):
    def test_negative_promo_raises(self):
        with self.assertRaises(ValueError):
            apply_discount(100.0, 2, promo_pct=-0.1)

    def test_zero_quantity_no_discount(self):
        self.assertEqual(apply_discount(49.99, 0, promo_pct=0.0), 49.99)

    def test_clamps_extreme_promo(self):
        self.assertEqual(apply_discount(250.0, 12, promo_pct=2.0), 0.0)

    def test_rounding_precision(self):
        self.assertEqual(apply_discount(10.0, 5, promo_pct=0.0), 9.5)
        self.assertEqual(apply_discount(19.95, 10, promo_pct=0.1), 14.96)


if __name__ == "__main__":
    unittest.main()
