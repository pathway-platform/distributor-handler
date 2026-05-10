"""Parallel Search API client.

Used only for verifying that a Google Places candidate actually supplies the
target ingredients (and to fish out a procurement email). `/v1/search` returns
ranked web excerpts — we apply heuristic extraction (email regex, substring
match, confidence from corroboration) to produce the schema the orchestrator
expects.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

import httpx

from app.config import PARALLEL_TIMEOUT_S, get_settings


logger = logging.getLogger(__name__)


class ParallelError(Exception):
    """Transient or permanent failure from Parallel."""


EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PROCUREMENT_PREFIXES = ("sales", "orders", "info", "purchasing", "wholesale", "contact")


@dataclass
class _ParallelEvidence:
    text: str
    top_url: str | None
    result_count: int


# ---------- low-level HTTP ----------

async def _call_search(
    objective: str,
    search_queries: list[str],
) -> dict[str, Any]:
    """Parallel /v1/search accepts only `objective` + `search_queries`."""
    settings = get_settings()
    if not settings.parallel_api_key:
        raise ParallelError("PARALLEL_API_KEY is not configured")

    url = settings.parallel_api_base.rstrip("/") + settings.parallel_search_path
    body = {
        "objective": objective,
        "search_queries": search_queries,
    }
    headers = {
        "x-api-key": settings.parallel_api_key,
        "Content-Type": "application/json",
    }

    try:
        async with httpx.AsyncClient(timeout=PARALLEL_TIMEOUT_S) as client:
            resp = await client.post(url, json=body, headers=headers)
            if resp.status_code >= 400:
                logger.warning(
                    "Parallel %s -> %d body=%s",
                    settings.parallel_search_path,
                    resp.status_code,
                    resp.text[:600],
                )
                raise ParallelError(
                    f"Parallel HTTP {resp.status_code}: {resp.text[:300]}"
                )
            return resp.json()
    except httpx.HTTPError as e:
        raise ParallelError(f"Parallel HTTP error: {e}") from e


def _evidence_from_response(payload: dict[str, Any]) -> _ParallelEvidence:
    results = payload.get("results") or []
    chunks: list[str] = []
    top_url: str | None = None
    for i, r in enumerate(results):
        if i == 0:
            top_url = r.get("url")
        title = r.get("title") or ""
        url = r.get("url") or ""
        excerpts = r.get("excerpts") or r.get("content") or []
        if isinstance(excerpts, str):
            excerpts = [excerpts]
        chunks.append(f"[{title} | {url}]\n" + "\n".join(excerpts))
    return _ParallelEvidence(text="\n\n".join(chunks), top_url=top_url, result_count=len(results))


# ---------- heuristic extraction ----------

def _extract_email(text: str, business_name: str | None = None) -> str | None:
    candidates = EMAIL_RE.findall(text or "")
    if not candidates:
        return None
    # Prefer procurement-style addresses.
    for prefix in PROCUREMENT_PREFIXES:
        for c in candidates:
            if c.lower().startswith(prefix + "@"):
                return c
    if business_name:
        slug = re.sub(r"[^a-z]", "", business_name.lower())
        for c in candidates:
            if slug and slug[:6] in c.lower():
                return c
    return candidates[0]


def _extract_confirmed_ingredients(text: str, ingredients: list[str]) -> tuple[list[str], list[str]]:
    confirmed: list[str] = []
    unconfirmed: list[str] = []
    if not text:
        return [], list(ingredients)
    lower = text.lower()
    for ing in ingredients:
        token = ing.strip().lower()
        if token and token in lower:
            confirmed.append(ing)
        else:
            unconfirmed.append(ing)
    return confirmed, unconfirmed


def _derive_confidence(supplies: bool, confirmed_count: int, evidence: _ParallelEvidence) -> str:
    if not supplies:
        return "low"
    if evidence.result_count >= 3 and confirmed_count >= 2:
        return "high"
    if evidence.result_count >= 2 and confirmed_count >= 1:
        return "medium"
    if confirmed_count >= 1:
        return "medium"
    return "low"


# ---------- public API ----------

async def verify_with_parallel(
    *,
    name: str,
    address: str | None,
    website: str | None,
    ingredients: list[str],
) -> dict[str, Any]:
    """Verify whether an existing business supplies the given ingredients."""
    ingredient_list = ", ".join(ingredients)
    objective = (
        f"Verify whether the business named '{name}' located at '{address or 'unknown'}' "
        f"(website: {website or 'unknown'}) supplies the following ingredients to restaurants: "
        f"{ingredient_list}. Check their website and any other available sources. "
        "Return: whether they supply this category, the specific ingredients from the list "
        "they confirm carrying, the specific ingredients they do NOT carry, your confidence "
        "level, the best business email for procurement inquiries (e.g., sales@, orders@, info@), "
        "and the source URL where you found the information."
    )
    queries = [
        f"{name} {address or ''} ingredients supplied",
        f"{name} {website or ''} contact email procurement",
        f"{name} {' '.join(ingredients[:3])} wholesale",
    ]

    payload = await _call_search(objective, [q.strip() for q in queries if q.strip()])
    evidence = _evidence_from_response(payload)

    confirmed, unconfirmed = _extract_confirmed_ingredients(evidence.text, ingredients)
    supplies = bool(confirmed) or "supply" in evidence.text.lower() or "wholesale" in evidence.text.lower()
    email = _extract_email(evidence.text, name)
    confidence = _derive_confidence(supplies, len(confirmed), evidence)

    return {
        "supplies_category": supplies and bool(confirmed),
        "ingredients_confirmed": confirmed,
        "ingredients_unconfirmed": unconfirmed,
        "confidence": confidence,
        "email": email,
        "source_url": evidence.top_url,
    }


