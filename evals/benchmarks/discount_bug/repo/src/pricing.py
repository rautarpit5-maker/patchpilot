"""Pricing and discount calculation utilities."""


def apply_discount(subtotal: float, quantity: int, promo_pct: float = 0.0) -> float:
    if subtotal < 0:
        raise ValueError("subtotal must be non-negative")
    tier_discount = 0.0
    if quantity > 10:
        tier_discount = 0.15
    elif quantity > 5:
        tier_discount = 0.05
    total_pct = tier_discount + promo_pct
    return round(subtotal * (1 - total_pct), 2)
