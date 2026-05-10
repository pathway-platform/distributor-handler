"""Per-ingredient distributor scoring and order plan.

For each ingredient, score every candidate quote on weighted factors
(price / lead_time / moq / payment / coverage), pick a winner + runner-up,
group winners by distributor into a recommended order plan, surface
uncovered ingredients, and total the estimated cost.

Quantities come from the most recent rfp_line_items row per ingredient. We
compare quotes pairwise within an ingredient's candidate set, so units and
currencies don't have to match across ingredients — only within one.
"""

from __future__ import annotations

import logging
from typing import Any

from app import db


logger = logging.getLogger(__name__)


DEFAULT_WEIGHTS: dict[str, float] = {
    "price": 0.5,
    "lead_time": 0.2,
    "moq": 0.15,
    "payment": 0.1,
    "coverage": 0.05,
}


def compute_recommendations(
    *,
    weights: dict[str, float] | None = None,
    include_partial: bool = False,
) -> dict[str, Any]:
    weights = _normalize_weights(weights)

    quotes = db.fetch_quotes_for_recommendations(include_partial=include_partial)
    rfp_by_ingredient = db.fetch_rfp_line_items_by_ingredient()

    # Distributor-level coverage: how many distinct ingredients did this
    # distributor quote (priced) for? Used in the coverage component.
    coverage_count: dict[int, int] = {}
    for q in quotes:
        priced = sum(
            1
            for li in (q["line_items"] or [])
            if li.get("ingredient_id") is not None and li.get("unit_price") is not None
        )
        coverage_count[int(q["distributor_id"])] = priced
    max_coverage = max(coverage_count.values()) if coverage_count else 1

    # Bucket candidate line items per ingredient.
    candidates_by_ingredient: dict[int, list[dict]] = {}
    for q in quotes:
        for li in q["line_items"] or []:
            ing_id = li.get("ingredient_id")
            if ing_id is None or li.get("unit_price") is None:
                continue  # only price-bearing items can be ranked
            candidate = {
                "distributor_id": int(q["distributor_id"]),
                "distributor_name": q["distributor_name"],
                "payment_terms": q.get("payment_terms"),
                "unit_price": _to_float(li.get("unit_price")),
                "currency": li.get("currency"),
                "price_unit": li.get("price_unit"),
                "minimum_order_qty": _to_float(li.get("minimum_order_qty")),
                "minimum_order_unit": li.get("minimum_order_unit"),
                "lead_time_days": _to_int(li.get("lead_time_days")),
            }
            candidates_by_ingredient.setdefault(int(ing_id), []).append(candidate)

    per_ingredient: list[dict[str, Any]] = []
    orders_by_distributor: dict[int, dict[str, Any]] = {}
    total_cost = 0.0
    currency_votes: dict[str, int] = {}

    for ing_id, ing in sorted(rfp_by_ingredient.items()):
        candidates = candidates_by_ingredient.get(ing_id, [])
        if not candidates:
            # Skip ingredients with no priced quote — only include ingredients
            # that have at least one complete quote backing them.
            continue

        scored = _score_candidates(candidates, weights, coverage_count, max_coverage)
        scored.sort(key=lambda c: c["score"], reverse=True)
        winner = scored[0]

        for c in scored:
            if c.get("currency"):
                currency_votes[c["currency"]] = currency_votes.get(c["currency"], 0) + 1

        candidate_dicts = [
            {**_public_candidate(c), "is_recommended": (i == 0)}
            for i, c in enumerate(scored)
        ]

        per_ingredient.append(
            {
                "ingredient_id": ing_id,
                "ingredient_name": ing["canonical_name"],
                "category": ing["category"],
                "quantity_requested": _to_float(ing["quantity"]),
                "unit_requested": ing["unit"],
                "recommended_distributor_id": winner["distributor_id"],
                "candidates": candidate_dicts,
            }
        )

        # Add to recommended_orders, grouped by winner distributor.
        d_id = winner["distributor_id"]
        rfp_qty = _to_float(ing["quantity"]) or 0.0
        unit_price = winner["unit_price"] or 0.0
        subtotal = rfp_qty * unit_price
        bucket = orders_by_distributor.setdefault(
            d_id,
            {
                "distributor_id": d_id,
                "distributor_name": winner["distributor_name"],
                "ingredients": [],
                "subtotal": 0.0,
            },
        )
        bucket["ingredients"].append(
            {
                "ingredient_id": ing_id,
                "name": ing["canonical_name"],
                "quantity": rfp_qty,
                "unit": ing["unit"],
                "unit_price": unit_price,
                "currency": winner.get("currency"),
                "subtotal": round(subtotal, 2),
            }
        )
        bucket["subtotal"] = round(bucket["subtotal"] + subtotal, 2)
        total_cost += subtotal

    # Pick the most-quoted currency as the "headline" currency.
    headline_currency = (
        max(currency_votes.items(), key=lambda kv: kv[1])[0] if currency_votes else None
    )

    return {
        "weights": weights,
        "include_partial": include_partial,
        "currency": headline_currency,
        "per_ingredient": per_ingredient,
        "recommended_orders": list(orders_by_distributor.values()),
        "total_estimated_cost": round(total_cost, 2),
    }


# ----- scoring -----


def _score_candidates(
    candidates: list[dict],
    weights: dict[str, float],
    coverage_count: dict[int, int],
    max_coverage: int,
) -> list[dict]:
    if not candidates:
        return []

    prices = [c["unit_price"] for c in candidates if c["unit_price"] is not None]
    leads = [c["lead_time_days"] for c in candidates if c["lead_time_days"] is not None]
    moqs = [c["minimum_order_qty"] for c in candidates if c["minimum_order_qty"] is not None]

    p_min, p_max = (min(prices), max(prices)) if prices else (0.0, 0.0)
    l_min, l_max = (min(leads), max(leads)) if leads else (0, 0)
    m_min, m_max = (min(moqs), max(moqs)) if moqs else (0.0, 0.0)

    out: list[dict] = []
    for c in candidates:
        price_score = _normalize_lower_better(c["unit_price"], p_min, p_max)
        lead_score = _normalize_lower_better(c["lead_time_days"], l_min, l_max)
        moq_score = _normalize_lower_better(c["minimum_order_qty"], m_min, m_max)
        payment_score = _payment_score(c.get("payment_terms"))
        cov = coverage_count.get(c["distributor_id"], 0)
        coverage_score = (cov / max_coverage) if max_coverage else 0.0

        score = (
            weights["price"] * price_score
            + weights["lead_time"] * lead_score
            + weights["moq"] * moq_score
            + weights["payment"] * payment_score
            + weights["coverage"] * coverage_score
        )
        out.append({**c, "score": round(score, 4)})
    return out


def _normalize_lower_better(v, vmin, vmax) -> float:
    """Map [vmin, vmax] → [1, 0]; null → 0 (worst); equal range → 1 (all tied)."""
    if v is None:
        return 0.0
    if vmax == vmin:
        return 1.0
    return float(1.0 - (v - vmin) / (vmax - vmin))


def _payment_score(terms: str | None) -> float:
    """Crude lexical scoring; favors longer net terms."""
    if not terms:
        return 0.0
    t = terms.lower()
    if "net 60" in t or "net60" in t or "net 90" in t or "net90" in t:
        return 1.0
    if "net 30" in t or "net30" in t:
        return 0.9
    if "net 15" in t or "net15" in t:
        return 0.7
    if "net 7" in t or "net7" in t:
        return 0.5
    if any(k in t for k in ("prepaid", "pia", "cod", "cash on delivery", "cash")):
        return 0.2
    return 0.5


def _normalize_weights(w: dict[str, float] | None) -> dict[str, float]:
    base = dict(DEFAULT_WEIGHTS)
    if w:
        for k, v in w.items():
            if k in base and v is not None:
                base[k] = float(v)
    total = sum(base.values()) or 1.0
    return {k: v / total for k, v in base.items()}


def _public_candidate(c: dict | None) -> dict | None:
    if c is None:
        return None
    return {
        "distributor_id": c["distributor_id"],
        "distributor_name": c["distributor_name"],
        "unit_price": c["unit_price"],
        "currency": c.get("currency"),
        "price_unit": c.get("price_unit"),
        "minimum_order_qty": c.get("minimum_order_qty"),
        "minimum_order_unit": c.get("minimum_order_unit"),
        "lead_time_days": c.get("lead_time_days"),
        "payment_terms": c.get("payment_terms"),
        "score": c["score"],
    }


def _to_float(v) -> float | None:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _to_int(v) -> int | None:
    if v is None:
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None
