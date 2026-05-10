"""Distributor discovery orchestrator.

Per-category pipeline:
  Google Places (discovery) → Parallel (verify each candidate, concurrent) →
  if any ingredient under-covered, escalate radius and retry; after escalation
  cap, accept the gap. Then greedy selection, persistence, response.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from app import db
from app.config import (
    DEFAULT_RADIUS_M,
    MAX_RADIUS_ESCALATIONS,
    PARALLEL_VERIFY_CONCURRENCY,
    RADIUS_ESCALATION_FACTOR,
)
from app.db import normalize_business_key
from app.models import (
    CategorySummary,
    DistributorOut,
    FetchDistributorsResponse,
    Geocoded,
    RunConfig,
)
from app.services.geocoding import GeocodingError, geocode_address
from app.services.google_places import PlaceCandidate, search_places_for_category
from app.services.parallel import ParallelError, verify_with_parallel
from app.services.selection import greedy_select_distributors


logger = logging.getLogger(__name__)


class EmptyMenuError(Exception):
    pass


class AllProvidersFailedError(Exception):
    pass


# ------------------------- entry point -------------------------

async def run(cfg: RunConfig) -> FetchDistributorsResponse:
    geocode = await geocode_address(cfg.address)  # may raise GeocodingError → 400

    ingredients_by_cat = await asyncio.to_thread(db.fetch_non_utility_ingredients)
    if not ingredients_by_cat:
        raise EmptyMenuError("No non-utility ingredients found")

    category_results: dict[str, dict[str, Any]] = {}
    places_failed_categories = 0

    for category, ingredients in ingredients_by_cat.items():
        ing_names = [name for _, name in ingredients]
        radius = cfg.radii_m.get(category, DEFAULT_RADIUS_M.get(category, 50_000))

        cat_outcome = await _process_category(
            category=category,
            ingredient_names=ing_names,
            base_radius=radius,
            location=(geocode.lat, geocode.lng),
            top_n=cfg.top_n,
        )
        if cat_outcome["places_failed_all_attempts"]:
            places_failed_categories += 1

        category_results[category] = {
            **cat_outcome,
            "ingredient_id_by_name": {name: iid for iid, name in ingredients},
        }

    if places_failed_categories == len(category_results):
        raise AllProvidersFailedError("Google Places failed for every category")

    merged_distributors = _merge_across_categories(category_results)
    await asyncio.to_thread(_persist, merged_distributors, category_results)

    return _build_response(
        cfg=cfg,
        geocode_lat=geocode.lat,
        geocode_lng=geocode.lng,
        category_results=category_results,
        merged_distributors=merged_distributors,
    )


# ------------------------- per-category pipeline -------------------------

async def _process_category(
    *,
    category: str,
    ingredient_names: list[str],
    base_radius: int,
    location: tuple[float, float],
    top_n: int,
) -> dict[str, Any]:
    """Run discovery + verification, escalating radius up to MAX_RADIUS_ESCALATIONS
    times if any ingredient is under-covered. After the cap, accept the gap."""
    radius = base_radius
    last_pool: list[dict[str, Any]] = []
    discovery_path_parts: list[str] = []
    radius_escalated_to: int | None = None
    places_failed_all_attempts = True

    for attempt in range(MAX_RADIUS_ESCALATIONS + 1):  # 1×, 1.5×, 2.25×
        pool, path_parts, places_failed = await _run_subpipeline(
            category=category,
            ingredient_names=ingredient_names,
            radius_m=radius,
            location=location,
        )
        last_pool = pool
        discovery_path_parts = path_parts
        if not places_failed:
            places_failed_all_attempts = False

        coverage = _compute_coverage(pool, ingredient_names)
        if all(coverage[ing] >= top_n for ing in ingredient_names):
            break

        if attempt < MAX_RADIUS_ESCALATIONS:
            radius = int(radius * RADIUS_ESCALATION_FACTOR)
            radius_escalated_to = radius
            logger.info("escalating radius: category=%s new_radius_m=%d", category, radius)
        else:
            break

    selected = greedy_select_distributors(last_pool, ingredient_names, top_n)
    selected_coverage = _compute_coverage(selected, ingredient_names)

    return {
        "selected": selected,
        "discovery_path": " + ".join(_dedupe(discovery_path_parts)) or "none",
        "radius_escalated_to_m": radius_escalated_to,
        "ingredient_coverage": selected_coverage,
        "final_radius_m": radius,
        "places_failed_all_attempts": places_failed_all_attempts,
    }


async def _run_subpipeline(
    *,
    category: str,
    ingredient_names: list[str],
    radius_m: int,
    location: tuple[float, float],
) -> tuple[list[dict[str, Any]], list[str], bool]:
    """Google Places discovery + Parallel verification.

    Returns (verified_pool, discovery_path_parts, places_failed).
    """
    discovery_path: list[str] = []
    places_failed = False

    try:
        places = await search_places_for_category(category, location, radius_m)
    except Exception as e:  # noqa: BLE001
        logger.warning("Google Places failed for category=%s: %s", category, e)
        places = []
        places_failed = True

    if places:
        discovery_path.append("google_places")

    verified_pool: list[dict[str, Any]] = []
    if places:
        verified_pool = await _verify_candidates_concurrently(
            places=places,
            ingredient_names=ingredient_names,
            radius_m=radius_m,
        )
        if verified_pool:
            discovery_path.append("parallel_verify")

    return verified_pool, discovery_path, places_failed


async def _verify_candidates_concurrently(
    *,
    places: list[PlaceCandidate],
    ingredient_names: list[str],
    radius_m: int,
) -> list[dict[str, Any]]:
    sem = asyncio.Semaphore(PARALLEL_VERIFY_CONCURRENCY)

    async def _one(p: PlaceCandidate) -> dict[str, Any] | None:
        async with sem:
            try:
                v = await verify_with_parallel(
                    name=p.name,
                    address=p.address,
                    website=p.website,
                    ingredients=ingredient_names,
                )
            except ParallelError as e:
                logger.info("verify failed for %s: %s", p.name, e)
                return None

            if not v.get("supplies_category"):
                return None
            if v.get("confidence") not in ("high", "medium"):
                return None
            confirmed = v.get("ingredients_confirmed") or []
            if not confirmed:
                return None

            return {
                "place_id": p.place_id,
                "name": p.name,
                "address": p.address,
                "phone": p.phone,
                "email": v.get("email"),
                "website": p.website,
                "lat": p.lat,
                "lng": p.lng,
                "rating": p.rating,
                "review_count": p.review_count,
                "business_status": p.business_status,
                "ingredients_confirmed": list(confirmed),
                "ingredients_unconfirmed": list(v.get("ingredients_unconfirmed") or []),
                "confidence": v.get("confidence"),
                "discovery_source": "google_places",
                "verification_method": "parallel_verified",
                "search_radius_used_m": radius_m,
            }

    results = await asyncio.gather(*[_one(p) for p in places])
    return [r for r in results if r is not None]


# ------------------------- helpers -------------------------

def _compute_coverage(pool: list[dict[str, Any]], ingredient_names: list[str]) -> dict[str, int]:
    cov = {ing: 0 for ing in ingredient_names}
    for d in pool:
        for ing in d.get("ingredients_confirmed", []):
            if ing in cov:
                cov[ing] += 1
    return cov


def _merge_into_pool(pool: list[dict[str, Any]], cand: dict[str, Any]) -> None:
    """Add `cand` to `pool`, deduping by place_id or normalized (name, address).
    On collision, prefer google_places metadata; union ingredients_confirmed."""
    if not cand.get("name"):
        return
    cand_key = cand.get("place_id") or normalize_business_key(cand["name"], cand.get("address"))
    for existing in pool:
        existing_key = existing.get("place_id") or normalize_business_key(
            existing["name"], existing.get("address")
        )
        if existing_key and existing_key == cand_key:
            existing["ingredients_confirmed"] = sorted(
                set(existing.get("ingredients_confirmed", []))
                | set(cand.get("ingredients_confirmed", []))
            )
            # fill missing fields from the newcomer
            for k in ("phone", "email", "website", "lat", "lng", "address"):
                if not existing.get(k) and cand.get(k):
                    existing[k] = cand[k]
            return
    pool.append(cand)


def _dedupe(items: list[str]) -> list[str]:
    seen, out = set(), []
    for x in items:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


# ------------------------- cross-category merge -------------------------

def _merge_across_categories(
    category_results: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Collapse selected distributors that appear in multiple categories into a
    single record.

    Distributor-level `verification_method` and `discovery_source` are derived
    once at the end from the strongest values across all category records, so
    the result is independent of category iteration order:
      - verification_method: parallel_verified > parallel_fallback
      - discovery_source:    google_places   > parallel
    Per-row `distributor_ingredient.verification_method` keeps its own
    per-category value (handled at persistence time).
    """
    merged: dict[str, dict[str, Any]] = {}

    for category, result in category_results.items():
        for d in result["selected"]:
            key = d.get("place_id") or normalize_business_key(d["name"], d.get("address"))
            if not key:
                continue
            if key not in merged:
                m = {
                    "place_id": d.get("place_id"),
                    "name": d["name"],
                    "address": d.get("address"),
                    "phone": d.get("phone"),
                    "email": d.get("email"),
                    "website": d.get("website"),
                    "lat": d.get("lat"),
                    "lng": d.get("lng"),
                    "rating": d.get("rating"),
                    "review_count": d.get("review_count"),
                    "business_status": d.get("business_status"),
                    "search_radius_used_m": d["search_radius_used_m"],
                    "categories": set(),
                    "verified_categories": set(),
                    "supplied_ingredients": set(),
                    "confidence": d.get("confidence"),
                    "category_records": [],
                }
                merged[key] = m
            else:
                m = merged[key]
                # Prefer google_places metadata when it shows up in any pass —
                # richer fields (place_id, rating, review_count, etc.) never
                # get overwritten by a Parallel-only re-discovery.
                if d["discovery_source"] == "google_places":
                    for k in (
                        "place_id",
                        "phone",
                        "lat",
                        "lng",
                        "rating",
                        "review_count",
                        "business_status",
                    ):
                        if not m.get(k) and d.get(k):
                            m[k] = d[k]
                # Fill in any other still-missing fields.
                for k in ("address", "phone", "email", "website", "lat", "lng"):
                    if not m.get(k) and d.get(k):
                        m[k] = d[k]
                # Smallest radius (most specific) wins.
                if d["search_radius_used_m"] < m["search_radius_used_m"]:
                    m["search_radius_used_m"] = d["search_radius_used_m"]
                m["confidence"] = _stronger_confidence(m.get("confidence"), d.get("confidence"))

            m["categories"].add(category)
            if d.get("ingredients_confirmed"):
                m["verified_categories"].add(category)
            m["supplied_ingredients"].update(d.get("ingredients_confirmed", []))
            m["category_records"].append(
                {
                    "category": category,
                    "ingredients_confirmed": list(d.get("ingredients_confirmed", [])),
                    "verification_method": d["verification_method"],
                    "discovery_source": d["discovery_source"],
                    "confidence": d.get("confidence"),
                }
            )

    # Derive distributor-level verification_method & discovery_source once,
    # taking the strongest value across all category records.
    for m in merged.values():
        records = m["category_records"]
        m["verification_method"] = _strongest_verification_method(
            r["verification_method"] for r in records
        )
        m["discovery_source"] = _strongest_discovery_source(
            r["discovery_source"] for r in records
        )

    # Convert sets to sorted lists for stable output.
    out = []
    for m in merged.values():
        m["categories"] = sorted(m["categories"])
        m["verified_categories"] = sorted(m["verified_categories"])
        m["supplied_ingredients"] = sorted(m["supplied_ingredients"])
        out.append(m)
    return out


_CONF_RANK = {"high": 3, "medium": 2, "low": 1, None: 0}
_VERIF_RANK = {"parallel_verified": 2, "parallel_fallback": 1}
_SOURCE_RANK = {"google_places": 2, "parallel": 1}


def _stronger_confidence(a: str | None, b: str | None) -> str | None:
    return a if _CONF_RANK.get(a, 0) >= _CONF_RANK.get(b, 0) else b


def _strongest_verification_method(methods) -> str:
    """parallel_verified > parallel_fallback. Returns parallel_fallback if input is empty."""
    best = "parallel_fallback"
    best_rank = _VERIF_RANK[best]
    for m in methods:
        r = _VERIF_RANK.get(m, 0)
        if r > best_rank:
            best, best_rank = m, r
    return best


def _strongest_discovery_source(sources) -> str:
    """google_places > parallel. Returns parallel if input is empty."""
    best = "parallel"
    best_rank = _SOURCE_RANK[best]
    for s in sources:
        r = _SOURCE_RANK.get(s, 0)
        if r > best_rank:
            best, best_rank = s, r
    return best


# ------------------------- persistence -------------------------

def _persist(
    merged_distributors: list[dict[str, Any]],
    category_results: dict[str, dict[str, Any]],
) -> None:
    """Upsert distributors and write match rows for confirmed ingredients only."""
    for m in merged_distributors:
        distributor_id = db.upsert_distributor(
            {
                "place_id": m.get("place_id"),
                "name": m["name"],
                "address": m.get("address"),
                "phone": m.get("phone"),
                "email": m.get("email"),
                "website": m.get("website"),
                "lat": m.get("lat"),
                "lng": m.get("lng"),
                "categories": m["categories"],
                "verified_categories": m["verified_categories"],
                "verification_method": m["verification_method"],
                "discovery_source": m["discovery_source"],
                "rating": m.get("rating"),
                "review_count": m.get("review_count"),
                "business_status": m.get("business_status"),
            }
        )

        match_rows = []
        for record in m["category_records"]:
            cat = record["category"]
            ing_id_by_name = category_results[cat]["ingredient_id_by_name"]
            for ing_name in record["ingredients_confirmed"]:
                ing_id = ing_id_by_name.get(ing_name)
                if ing_id is None:
                    continue
                match_rows.append(
                    (
                        distributor_id,
                        ing_id,
                        record["verification_method"],
                        record["confidence"],
                    )
                )
        # Dedupe match rows by (distributor_id, ingredient_id), keeping the
        # strongest verification_method (parallel_verified > parallel_fallback).
        deduped: dict[tuple[int, int], tuple[int, int, str, str | None]] = {}
        for row in match_rows:
            k = (row[0], row[1])
            if k not in deduped or _verif_rank(row[2]) > _verif_rank(deduped[k][2]):
                deduped[k] = row
        db.upsert_ingredient_matches(list(deduped.values()))
        m["_db_id"] = distributor_id


def _verif_rank(method: str) -> int:
    return 2 if method == "parallel_verified" else 1


# ------------------------- response building -------------------------

def _build_response(
    *,
    cfg: RunConfig,
    geocode_lat: float,
    geocode_lng: float,
    category_results: dict[str, dict[str, Any]],
    merged_distributors: list[dict[str, Any]],
) -> FetchDistributorsResponse:
    distributors_out = [
        DistributorOut(
            id=m["_db_id"],
            name=m["name"],
            address=m.get("address"),
            phone=m.get("phone"),
            email=m.get("email"),
            website=m.get("website"),
            lat=m.get("lat"),
            lng=m.get("lng"),
            categories=m["categories"],
            verified_categories=m["verified_categories"],
            verification_method=m["verification_method"],
            discovery_source=m["discovery_source"],
            rating=m.get("rating"),
            review_count=m.get("review_count"),
            supplied_ingredients=m["supplied_ingredients"],
            search_radius_used_m=m["search_radius_used_m"],
            confidence=m.get("confidence"),
        )
        for m in merged_distributors
    ]

    summary = {
        cat: CategorySummary(
            selected_count=len(res["selected"]),
            discovery_path=res["discovery_path"],
            radius_escalated_to_m=res["radius_escalated_to_m"],
            ingredient_coverage=res["ingredient_coverage"],
        )
        for cat, res in category_results.items()
    }

    return FetchDistributorsResponse(
        restaurant_address=cfg.address,
        geocoded=Geocoded(lat=geocode_lat, lng=geocode_lng),
        categories_processed=list(category_results.keys()),
        distributors=distributors_out,
        category_summary=summary,
    )


# Re-export for the route handler's exception mapping.
__all__ = [
    "run",
    "EmptyMenuError",
    "AllProvidersFailedError",
    "GeocodingError",
]
