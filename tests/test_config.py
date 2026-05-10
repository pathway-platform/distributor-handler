from app.config import (
    CATEGORY_QUERIES,
    DEFAULT_RADIUS_M,
    radius_param_for_category,
)


def test_every_category_has_queries():
    for cat in DEFAULT_RADIUS_M:
        assert cat in CATEGORY_QUERIES
        assert CATEGORY_QUERIES[cat], f"{cat} has no queries"


def test_radius_param_naming():
    assert radius_param_for_category("produce") == "radius_produce_m"
    assert radius_param_for_category("dry_goods") == "radius_dry_goods_m"
    assert radius_param_for_category("specialty") == "radius_specialty_m"


def test_default_radii_match_spec():
    assert DEFAULT_RADIUS_M["produce"] == 50_000
    assert DEFAULT_RADIUS_M["meat"] == 50_000
    assert DEFAULT_RADIUS_M["seafood"] == 50_000
    assert DEFAULT_RADIUS_M["dairy"] == 50_000
    assert DEFAULT_RADIUS_M["dry_goods"] == 100_000
    assert DEFAULT_RADIUS_M["beverages"] == 80_000
    assert DEFAULT_RADIUS_M["specialty"] == 100_000
