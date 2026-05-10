"""Procurement-quantity computation.

Given an ingredient's daily total demand (already aggregated upstream into
`pathway.ingredients.daily_total_quantity`), produce a buffered, unit-rounded
purchase quantity for a given procurement window.
"""

from __future__ import annotations

import math
from typing import Any

from app.config import CATEGORY_TO_WINDOW_CLASS


def round_up_purchase_unit(qty: float, unit: str) -> tuple[float, str]:
    """Round up to a sensible purchase unit. Grams ≥1000 → kg, ml ≥1000 → l.
    Otherwise round up within the source unit."""
    if unit == "g" and qty >= 1000:
        return float(math.ceil(qty / 1000)), "kg"
    if unit == "ml" and qty >= 1000:
        return float(math.ceil(qty / 1000)), "l"
    return float(math.ceil(qty)), unit


def compute_purchase_quantity(
    *,
    daily_total: float,
    unit: str,
    window_days: int,
    waste_buffer: float,
) -> tuple[float, str]:
    """Apply window + buffer + unit rounding."""
    raw = daily_total * window_days * (1.0 + waste_buffer)
    return round_up_purchase_unit(raw, unit)


def compute_purchase_plan(
    *,
    ingredients: list[dict[str, Any]],
    procurement_windows: dict[str, int],
    waste_buffer: float,
) -> dict[int, dict[str, Any]]:
    """Build {ingredient_id: {quantity, unit, window_days}} for fast lookup.

    `ingredients` rows must include id, category, unit, daily_total_quantity.
    Categories without a window-class mapping fall back to 'perishable'.
    """
    plan: dict[int, dict[str, Any]] = {}
    for ing in ingredients:
        category = ing["category"]
        window_class = CATEGORY_TO_WINDOW_CLASS.get(category, "perishable")
        window_days = procurement_windows.get(window_class, 7)

        qty, display_unit = compute_purchase_quantity(
            daily_total=float(ing["daily_total_quantity"]),
            unit=ing["unit"],
            window_days=window_days,
            waste_buffer=waste_buffer,
        )
        plan[int(ing["id"])] = {
            "quantity": qty,
            "unit": display_unit,
            "window_days": window_days,
            "category": category,
            "name": ing["canonical_name"],
        }
    return plan
