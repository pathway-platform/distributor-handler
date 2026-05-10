from app.services.selection import greedy_select_distributors


def _make(name, ings, source="google_places", reviews=10, rating=4.0, conf="medium"):
    return {
        "name": name,
        "address": f"{name} st",
        "ingredients_confirmed": list(ings),
        "discovery_source": source,
        "review_count": reviews,
        "rating": rating,
        "confidence": conf,
    }


def test_greedy_picks_high_coverage_first():
    pool = [
        _make("A", ["tomato"]),
        _make("B", ["tomato", "basil", "garlic"]),
        _make("C", ["basil"]),
    ]
    selected = greedy_select_distributors(pool, ["tomato", "basil", "garlic"], top_n=1)
    assert selected[0]["name"] == "B"


def test_greedy_covers_rare_ingredient_via_unique_carrier():
    pool = [
        _make("Big", ["tomato", "basil"]),
        _make("Niche", ["truffle oil"]),
        _make("AlsoBig", ["tomato", "basil"]),
    ]
    selected = greedy_select_distributors(pool, ["tomato", "basil", "truffle oil"], top_n=1)
    names = {d["name"] for d in selected}
    assert "Niche" in names


def test_greedy_respects_top_n():
    pool = [_make(f"D{i}", ["tomato"]) for i in range(5)]
    selected = greedy_select_distributors(pool, ["tomato"], top_n=3)
    assert len(selected) == 3


def test_greedy_stops_when_no_useful_addition():
    pool = [
        _make("A", ["tomato"]),
        _make("B", ["tomato"]),
        _make("C", ["tomato"]),
        _make("D", ["tomato"]),
    ]
    selected = greedy_select_distributors(pool, ["tomato"], top_n=2)
    assert len(selected) == 2


def test_tiebreak_prefers_google_places_over_parallel():
    pool = [
        _make("PlacesOne", ["tomato"], source="google_places", reviews=50),
        _make("ParallelOne", ["tomato"], source="parallel", reviews=500),
    ]
    selected = greedy_select_distributors(pool, ["tomato"], top_n=1)
    assert selected[0]["name"] == "PlacesOne"


def test_tiebreak_by_review_count_when_same_source():
    pool = [
        _make("Low", ["tomato"], reviews=10),
        _make("High", ["tomato"], reviews=200),
    ]
    selected = greedy_select_distributors(pool, ["tomato"], top_n=1)
    assert selected[0]["name"] == "High"


def test_partial_supply_distributor_kept():
    """A distributor that confirms 1 of 3 ingredients should still be picked."""
    pool = [
        _make("Partial", ["truffle oil"]),
        _make("Other", ["tomato", "basil"]),
    ]
    selected = greedy_select_distributors(
        pool, ["tomato", "basil", "truffle oil"], top_n=1
    )
    names = {d["name"] for d in selected}
    assert "Partial" in names
