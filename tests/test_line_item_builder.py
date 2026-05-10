from app.services.line_item_builder import (
    build_line_items,
    group_ingredients_by_category,
)


def _ing(id, name, category):
    return {
        "id": id,
        "canonical_name": name,
        "category": category,
        "unit": "kg",
        "daily_total_quantity": 1,
    }


def _plan_for(ingredients):
    return {
        i["id"]: {
            "quantity": 7.0,
            "unit": "kg",
            "window_days": 7 if i["category"] == "produce" else 30,
            "category": i["category"],
            "name": i["canonical_name"],
        }
        for i in ingredients
    }


def test_matched_only_when_no_other_menu_ingredients_in_category():
    ings = [_ing(1, "tomato", "produce"), _ing(2, "basil", "produce")]
    line_items = build_line_items(
        matched_ingredient_ids=[1, 2],
        purchase_plan=_plan_for(ings),
        ingredients_by_category=group_ingredients_by_category(ings),
    )
    assert {li["name"] for li in line_items} == {"tomato", "basil"}
    assert all(not li["is_upsell"] for li in line_items)


def test_upsell_adds_unmatched_ingredients_in_matched_category():
    ings = [
        _ing(1, "tomato", "produce"),
        _ing(2, "basil", "produce"),
        _ing(3, "truffle oil", "produce"),
    ]
    line_items = build_line_items(
        matched_ingredient_ids=[1, 2],
        purchase_plan=_plan_for(ings),
        ingredients_by_category=group_ingredients_by_category(ings),
    )
    by_name = {li["name"]: li for li in line_items}
    assert by_name["tomato"]["is_upsell"] is False
    assert by_name["basil"]["is_upsell"] is False
    assert by_name["truffle oil"]["is_upsell"] is True


def test_no_upsell_into_categories_distributor_doesnt_supply():
    ings = [
        _ing(1, "tomato", "produce"),
        _ing(2, "milk", "dairy"),  # different category — must NOT appear
    ]
    line_items = build_line_items(
        matched_ingredient_ids=[1],
        purchase_plan=_plan_for(ings),
        ingredients_by_category=group_ingredients_by_category(ings),
    )
    assert {li["name"] for li in line_items} == {"tomato"}


def test_no_duplicate_when_matched_id_also_in_category_pool():
    ings = [_ing(1, "tomato", "produce"), _ing(2, "basil", "produce")]
    line_items = build_line_items(
        matched_ingredient_ids=[1],
        purchase_plan=_plan_for(ings),
        ingredients_by_category=group_ingredients_by_category(ings),
    )
    names = [li["name"] for li in line_items]
    # tomato appears once with is_upsell=False, basil once with is_upsell=True
    assert names.count("tomato") == 1
    assert next(li for li in line_items if li["name"] == "tomato")["is_upsell"] is False
    assert next(li for li in line_items if li["name"] == "basil")["is_upsell"] is True


def test_distributor_categories_derived_from_matches_not_arbitrary_field():
    """Even if the distributor's `categories` JSON claims they cover dairy,
    the upsell only operates on categories where they have an actual match."""
    ings = [
        _ing(1, "tomato", "produce"),
        _ing(2, "milk", "dairy"),
        _ing(3, "cheese", "dairy"),
    ]
    line_items = build_line_items(
        matched_ingredient_ids=[1],  # only matched on produce, not dairy
        purchase_plan=_plan_for(ings),
        ingredients_by_category=group_ingredients_by_category(ings),
    )
    # No dairy items even though the distributor might claim dairy elsewhere.
    assert all(li["category"] == "produce" for li in line_items)
