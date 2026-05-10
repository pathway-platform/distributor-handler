from app.db import normalize_business_key
from app.orchestrator import _merge_into_pool


def test_normalize_strips_punctuation_and_case():
    a = normalize_business_key("Acme Produce Co.", "123 Main St, NY 10001")
    b = normalize_business_key("acme produce co", "123 main st ny 10001")
    assert a == b


def test_normalize_handles_none_address():
    assert normalize_business_key("Acme Co", None) == "acmeco"


def test_merge_into_pool_dedupes_by_place_id():
    pool = []
    _merge_into_pool(
        pool,
        {
            "place_id": "p1",
            "name": "Acme",
            "address": "123 Main",
            "ingredients_confirmed": ["tomato"],
            "discovery_source": "google_places",
            "verification_method": "parallel_verified",
            "search_radius_used_m": 50000,
            "confidence": "high",
        },
    )
    _merge_into_pool(
        pool,
        {
            "place_id": "p1",
            "name": "Acme",
            "address": "123 Main",
            "ingredients_confirmed": ["basil"],
            "discovery_source": "parallel",
            "verification_method": "parallel_fallback",
            "search_radius_used_m": 75000,
            "confidence": "medium",
        },
    )
    assert len(pool) == 1
    assert sorted(pool[0]["ingredients_confirmed"]) == ["basil", "tomato"]


def test_merge_into_pool_dedupes_by_name_address_when_no_place_id():
    pool = []
    _merge_into_pool(
        pool,
        {
            "place_id": None,
            "name": "Acme Produce Co.",
            "address": "123 Main St",
            "ingredients_confirmed": ["tomato"],
            "discovery_source": "parallel",
            "verification_method": "parallel_fallback",
            "search_radius_used_m": 50000,
            "confidence": "medium",
        },
    )
    _merge_into_pool(
        pool,
        {
            "place_id": None,
            "name": "acme produce co",
            "address": "123 main st",
            "ingredients_confirmed": ["basil"],
            "discovery_source": "parallel",
            "verification_method": "parallel_fallback",
            "search_radius_used_m": 50000,
            "confidence": "low",
        },
    )
    assert len(pool) == 1


def test_merge_into_pool_fills_missing_fields():
    pool = []
    _merge_into_pool(
        pool,
        {
            "place_id": "p1",
            "name": "Acme",
            "address": None,
            "phone": None,
            "email": None,
            "ingredients_confirmed": ["tomato"],
            "discovery_source": "google_places",
            "verification_method": "parallel_verified",
            "search_radius_used_m": 50000,
            "confidence": "high",
        },
    )
    _merge_into_pool(
        pool,
        {
            "place_id": "p1",
            "name": "Acme",
            "address": "123 Main",
            "phone": "555-1234",
            "email": "sales@acme.com",
            "ingredients_confirmed": [],
            "discovery_source": "google_places",
            "verification_method": "parallel_verified",
            "search_radius_used_m": 50000,
            "confidence": "high",
        },
    )
    assert pool[0]["address"] == "123 Main"
    assert pool[0]["phone"] == "555-1234"
    assert pool[0]["email"] == "sales@acme.com"
