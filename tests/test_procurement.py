from app.services.procurement import (
    compute_purchase_plan,
    compute_purchase_quantity,
    round_up_purchase_unit,
)


def test_round_up_grams_to_kg():
    qty, unit = round_up_purchase_unit(1500, "g")
    assert (qty, unit) == (2.0, "kg")


def test_round_up_ml_to_l():
    qty, unit = round_up_purchase_unit(1001, "ml")
    assert (qty, unit) == (2.0, "l")


def test_round_up_keeps_unit_when_under_threshold():
    qty, unit = round_up_purchase_unit(900, "g")
    assert (qty, unit) == (900.0, "g")


def test_round_up_unit_count():
    qty, unit = round_up_purchase_unit(7.2, "unit")
    assert (qty, unit) == (8.0, "unit")


def test_purchase_quantity_applies_window_and_buffer():
    # 1 kg/day * 7 days * 1.15 = 8.05 kg → rounds up to 9
    qty, unit = compute_purchase_quantity(
        daily_total=1.0, unit="kg", window_days=7, waste_buffer=0.15
    )
    assert (qty, unit) == (9.0, "kg")


def test_compute_purchase_plan_picks_window_class_by_category():
    ingredients = [
        {"id": 1, "canonical_name": "tomato", "category": "produce",
         "unit": "kg", "daily_total_quantity": 5},
        {"id": 2, "canonical_name": "flour", "category": "dry_goods",
         "unit": "kg", "daily_total_quantity": 2},
    ]
    plan = compute_purchase_plan(
        ingredients=ingredients,
        procurement_windows={"perishable": 7, "dry_good": 30, "frozen": 14},
        waste_buffer=0.15,
    )
    # produce → perishable → 7 days. 5 * 7 * 1.15 = 40.25 → 41
    assert plan[1]["window_days"] == 7
    assert plan[1]["quantity"] == 41.0
    # dry_goods → dry_good → 30 days. 2 * 30 * 1.15 = 69 → 69
    assert plan[2]["window_days"] == 30
    assert plan[2]["quantity"] == 69.0
