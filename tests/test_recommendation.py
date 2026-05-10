from app.services.recommendation import (
    DEFAULT_WEIGHTS,
    _normalize_lower_better,
    _normalize_weights,
    _payment_score,
    _score_candidates,
)


def test_normalize_lower_better_handles_equal_range():
    assert _normalize_lower_better(5, 5, 5) == 1.0


def test_normalize_lower_better_maps_min_to_one_and_max_to_zero():
    assert _normalize_lower_better(2, 2, 10) == 1.0
    assert _normalize_lower_better(10, 2, 10) == 0.0


def test_normalize_lower_better_treats_none_as_worst():
    assert _normalize_lower_better(None, 2, 10) == 0.0


def test_payment_score_orders_terms_correctly():
    assert _payment_score("Net 60") > _payment_score("Net 30")
    assert _payment_score("Net 30") > _payment_score("Net 15")
    assert _payment_score("Net 15") > _payment_score("Net 7")
    assert _payment_score("COD") < _payment_score("Net 7")
    assert _payment_score(None) == 0.0


def test_normalize_weights_keeps_relative_ratios_and_sums_to_one():
    out = _normalize_weights({"price": 1.0, "lead_time": 1.0})
    # Only price + lead_time were overridden but we still normalize across ALL
    # known weight keys (others kept their defaults). The result must sum to 1.
    assert abs(sum(out.values()) - 1.0) < 1e-9
    # Every default key is preserved.
    assert set(out.keys()) == set(DEFAULT_WEIGHTS.keys())


def test_score_candidates_picks_lowest_price_when_only_price_weighted():
    candidates = [
        {
            "distributor_id": 1,
            "distributor_name": "A",
            "unit_price": 10.0,
            "lead_time_days": 5,
            "minimum_order_qty": 10,
            "payment_terms": "Net 30",
        },
        {
            "distributor_id": 2,
            "distributor_name": "B",
            "unit_price": 5.0,
            "lead_time_days": 5,
            "minimum_order_qty": 10,
            "payment_terms": "Net 30",
        },
    ]
    weights = {"price": 1.0, "lead_time": 0.0, "moq": 0.0, "payment": 0.0, "coverage": 0.0}
    out = _score_candidates(candidates, weights, coverage_count={1: 5, 2: 5}, max_coverage=5)
    out.sort(key=lambda c: c["score"], reverse=True)
    assert out[0]["distributor_id"] == 2  # cheaper wins


def test_score_candidates_breaks_tie_with_lead_time():
    candidates = [
        {
            "distributor_id": 1,
            "distributor_name": "A",
            "unit_price": 10.0,
            "lead_time_days": 7,
            "minimum_order_qty": 10,
            "payment_terms": "Net 30",
        },
        {
            "distributor_id": 2,
            "distributor_name": "B",
            "unit_price": 10.0,
            "lead_time_days": 2,
            "minimum_order_qty": 10,
            "payment_terms": "Net 30",
        },
    ]
    weights = {"price": 0.5, "lead_time": 0.5, "moq": 0.0, "payment": 0.0, "coverage": 0.0}
    out = _score_candidates(candidates, weights, coverage_count={1: 1, 2: 1}, max_coverage=1)
    out.sort(key=lambda c: c["score"], reverse=True)
    assert out[0]["distributor_id"] == 2  # faster wins
