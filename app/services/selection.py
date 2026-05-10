"""Greedy per-ingredient distributor selection."""

from __future__ import annotations

from typing import Any


_CONFIDENCE_RANK = {"high": 3, "medium": 2, "low": 1, None: 0}


def greedy_select_distributors(
    verified_pool: list[dict[str, Any]],
    ingredients: list[str],
    top_n: int,
) -> list[dict[str, Any]]:
    """Greedy set-cover-style selection.

    `verified_pool` items must include keys:
      - name, address (for stable identity)
      - ingredients_confirmed: list[str] (subset of `ingredients`)
      - discovery_source: 'google_places' | 'parallel'
      - review_count: int | None
      - rating: float | None
      - confidence: 'high' | 'medium' | 'low' | None

    Returns the selected distributors in the order they were picked.
    """
    coverage = {ing: 0 for ing in ingredients}
    remaining = [d for d in verified_pool if d.get("ingredients_confirmed")]
    selected: list[dict[str, Any]] = []
    selected_keys: set[int] = set()

    while remaining and any(coverage[i] < top_n for i in coverage):
        best_idx = -1
        best_score = 0
        best_tiebreak: tuple = ()

        for idx, d in enumerate(remaining):
            if id(d) in selected_keys:
                continue
            score = sum(
                1
                for ing in d.get("ingredients_confirmed", [])
                if ing in coverage and coverage[ing] < top_n
            )
            if score == 0:
                continue
            tiebreak = (
                1 if d.get("discovery_source") == "google_places" else 0,
                d.get("review_count") or 0,
                d.get("rating") or 0.0,
                _CONFIDENCE_RANK.get(d.get("confidence"), 0),
            )
            if score > best_score or (score == best_score and tiebreak > best_tiebreak):
                best_idx = idx
                best_score = score
                best_tiebreak = tiebreak

        if best_idx == -1 or best_score == 0:
            break

        chosen = remaining[best_idx]
        selected.append(chosen)
        selected_keys.add(id(chosen))
        for ing in chosen.get("ingredients_confirmed", []):
            if ing in coverage:
                coverage[ing] += 1
        remaining = [d for d in remaining if id(d) not in selected_keys]

    return selected
