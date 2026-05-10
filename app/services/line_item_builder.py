"""Per-distributor line item assembly: matched + upsell.

Upsell logic: for each category C in which the distributor has at least one
matched ingredient, add every other menu ingredient in C as an `is_upsell=True`
line item. This is the "additional inquiry" channel — best-effort discovery
of supply we couldn't verify directly.
"""

from __future__ import annotations

from typing import Any


def build_line_items(
    *,
    matched_ingredient_ids: list[int],
    purchase_plan: dict[int, dict[str, Any]],
    ingredients_by_category: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Returns line item dicts: {ingredient_id, name, quantity, unit, window_days,
    is_upsell, category}.

    No duplicates: if an ingredient is in `matched_ingredient_ids`, it appears
    once with is_upsell=False even if it shows up in the upsell expansion.
    """
    matched_set = set(matched_ingredient_ids)
    out: list[dict[str, Any]] = []
    seen: set[int] = set()

    # Categories the distributor verifiably supplies — derived from the matches.
    matched_categories: set[str] = set()
    for ing_id in matched_ingredient_ids:
        plan = purchase_plan.get(ing_id)
        if plan is None:
            continue
        matched_categories.add(plan["category"])

        if ing_id in seen:
            continue
        out.append(
            {
                "ingredient_id": ing_id,
                "name": plan["name"],
                "quantity": plan["quantity"],
                "unit": plan["unit"],
                "window_days": plan["window_days"],
                "is_upsell": False,
                "category": plan["category"],
            }
        )
        seen.add(ing_id)

    # Upsell: every other menu ingredient in those categories.
    for cat in matched_categories:
        for ing in ingredients_by_category.get(cat, []):
            ing_id = int(ing["id"])
            if ing_id in matched_set or ing_id in seen:
                continue
            plan = purchase_plan.get(ing_id)
            if plan is None:
                continue
            out.append(
                {
                    "ingredient_id": ing_id,
                    "name": plan["name"],
                    "quantity": plan["quantity"],
                    "unit": plan["unit"],
                    "window_days": plan["window_days"],
                    "is_upsell": True,
                    "category": plan["category"],
                }
            )
            seen.add(ing_id)

    return out


def group_ingredients_by_category(
    ingredients: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for ing in ingredients:
        out.setdefault(ing["category"], []).append(ing)
    return out
