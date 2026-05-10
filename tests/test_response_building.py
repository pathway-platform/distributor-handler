from app.models import RunConfig
from app.orchestrator import _build_response, _merge_across_categories


def _selected_dict(name, ingredients, category_radius=50000, source="google_places"):
    return {
        "place_id": f"pid-{name}",
        "name": name,
        "address": f"{name} address",
        "phone": "555-0000",
        "email": f"sales@{name.lower()}.com",
        "website": f"https://{name.lower()}.com",
        "lat": 40.0,
        "lng": -73.0,
        "rating": 4.5,
        "review_count": 100,
        "business_status": "OPERATIONAL",
        "ingredients_confirmed": list(ingredients),
        "ingredients_unconfirmed": [],
        "confidence": "high",
        "discovery_source": source,
        "verification_method": "parallel_verified" if source == "google_places" else "parallel_fallback",
        "search_radius_used_m": category_radius,
    }


def test_build_response_shape():
    cat_results = {
        "produce": {
            "selected": [
                _selected_dict("Acme", ["tomato", "basil"]),
                _selected_dict("Niche", ["truffle oil"], source="parallel"),
            ],
            "discovery_path": "google_places + parallel_verify",
            "radius_escalated_to_m": None,
            "ingredient_coverage": {"tomato": 3, "basil": 3, "truffle oil": 3},
            "ingredient_id_by_name": {"tomato": 1, "basil": 2, "truffle oil": 3},
            "final_radius_m": 50000,
        }
    }
    merged = _merge_across_categories(cat_results)
    for i, m in enumerate(merged, start=1):
        m["_db_id"] = i

    cfg = RunConfig(address="1 Main St", top_n=3, radii_m={"produce": 50000})
    resp = _build_response(
        cfg=cfg,
        geocode_lat=40.0,
        geocode_lng=-73.0,
        category_results=cat_results,
        merged_distributors=merged,
    )

    assert resp.restaurant_address == "1 Main St"
    assert resp.geocoded.lat == 40.0
    assert resp.categories_processed == ["produce"]
    assert len(resp.distributors) == 2
    assert resp.category_summary["produce"].discovery_path == "google_places + parallel_verify"
    assert resp.category_summary["produce"].ingredient_coverage["tomato"] == 3
    # warnings field has been removed from the response.
    assert not hasattr(resp, "warnings")


def test_distributor_level_method_is_strongest_regardless_of_order():
    """If Acme is verified via Google Places in one category and re-discovered
    via Parallel fallback in another, the distributor row should report
    parallel_verified + google_places no matter which category ran first."""
    verified = _selected_dict("Acme", ["tomato"], source="google_places")
    fallback = _selected_dict("Acme", ["olive oil"], source="parallel")

    for ordering in (
        {"produce": verified, "dry_goods": fallback},
        {"dry_goods": fallback, "produce": verified},
    ):
        cat_results = {
            cat: {
                "selected": [d],
                "discovery_path": "x",
                "radius_escalated_to_m": None,
                "ingredient_coverage": {ing: 1 for ing in d["ingredients_confirmed"]},
                "ingredient_id_by_name": {
                    ing: i for i, ing in enumerate(d["ingredients_confirmed"], start=1)
                },
                "final_radius_m": 50000,
            }
            for cat, d in ordering.items()
        }
        merged = _merge_across_categories(cat_results)
        assert len(merged) == 1
        m = merged[0]
        assert m["verification_method"] == "parallel_verified"
        assert m["discovery_source"] == "google_places"
        # Richer Places metadata also survives.
        assert m["place_id"] == "pid-Acme"
        assert m["rating"] == 4.5
        assert m["review_count"] == 100


def test_distributor_level_method_falls_back_when_only_parallel():
    only_parallel = _selected_dict("Niche", ["truffle oil"], source="parallel")
    cat_results = {
        "specialty": {
            "selected": [only_parallel],
            "discovery_path": "parallel_discover",
            "radius_escalated_to_m": None,
            "ingredient_coverage": {"truffle oil": 1},
            "ingredient_id_by_name": {"truffle oil": 1},
            "final_radius_m": 100000,
        }
    }
    merged = _merge_across_categories(cat_results)
    assert merged[0]["verification_method"] == "parallel_fallback"
    assert merged[0]["discovery_source"] == "parallel"


def test_cross_category_distributor_merged_once():
    a_produce = _selected_dict("Acme", ["tomato"])
    a_dairy = _selected_dict("Acme", ["milk"])
    cat_results = {
        "produce": {
            "selected": [a_produce],
            "discovery_path": "google_places + parallel_verify",
            "radius_escalated_to_m": None,
            "ingredient_coverage": {"tomato": 1},
            "ingredient_id_by_name": {"tomato": 1},
            "final_radius_m": 50000,
        },
        "dairy": {
            "selected": [a_dairy],
            "discovery_path": "google_places + parallel_verify",
            "radius_escalated_to_m": None,
            "ingredient_coverage": {"milk": 1},
            "ingredient_id_by_name": {"milk": 2},
            "final_radius_m": 50000,
        },
    }
    merged = _merge_across_categories(cat_results)
    assert len(merged) == 1
    assert sorted(merged[0]["categories"]) == ["dairy", "produce"]
    assert sorted(merged[0]["supplied_ingredients"]) == ["milk", "tomato"]
