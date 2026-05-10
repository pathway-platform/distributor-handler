"""Google Places API (New) — Text Search v1.

Docs: https://developers.google.com/maps/documentation/places/web-service/text-search
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass

import httpx

from app.config import CATEGORY_QUERIES, PLACES_TIMEOUT_S, get_settings


logger = logging.getLogger(__name__)


PLACES_URL = "https://places.googleapis.com/v1/places:searchText"

# Google Places API (New) caps circle.radius at 50_000 m. For larger search
# areas we fall back to a rectangle locationBias circumscribing the desired
# circle.
PLACES_CIRCLE_MAX_M = 50_000
_METERS_PER_DEG_LAT = 111_320.0

FIELD_MASK = (
    "places.id,"
    "places.displayName,"
    "places.formattedAddress,"
    "places.location,"
    "places.websiteUri,"
    "places.nationalPhoneNumber,"
    "places.businessStatus,"
    "places.rating,"
    "places.userRatingCount"
)


@dataclass
class PlaceCandidate:
    place_id: str
    name: str
    address: str | None
    lat: float | None
    lng: float | None
    website: str | None
    phone: str | None
    business_status: str | None
    rating: float | None
    review_count: int | None


async def search_places_for_category(
    category: str,
    location: tuple[float, float],
    radius_m: int,
) -> list[PlaceCandidate]:
    """Run all configured text queries for a category, dedupe by place_id,
    filter to OPERATIONAL businesses."""
    settings = get_settings()
    if not settings.google_maps_api_key:
        logger.warning("GOOGLE_MAPS_API_KEY missing; skipping Places search for %s", category)
        return []

    queries = CATEGORY_QUERIES.get(category, [])
    if not queries:
        return []

    seen: dict[str, PlaceCandidate] = {}
    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": settings.google_maps_api_key,
        "X-Goog-FieldMask": FIELD_MASK,
    }

    async with httpx.AsyncClient(timeout=PLACES_TIMEOUT_S, headers=headers) as client:
        for query in queries:
            body = {
                "textQuery": query,
                "locationBias": _build_location_bias(location, radius_m),
            }
            try:
                resp = await client.post(PLACES_URL, json=body)
                if resp.status_code >= 400:
                    logger.warning(
                        "Places search %d for category=%s query=%r body=%s",
                        resp.status_code,
                        category,
                        query,
                        resp.text[:500],
                    )
                    continue
                data = resp.json()
            except httpx.HTTPError as e:
                logger.warning("Places search failed for category=%s query=%r: %s", category, query, e)
                continue

            for place in data.get("places") or []:
                cand = _parse_place(place)
                if cand is None:
                    continue
                seen.setdefault(cand.place_id, cand)

    operational = [c for c in seen.values() if c.business_status == "OPERATIONAL"]
    logger.info(
        "places: category=%s radius_m=%s raw=%d operational=%d",
        category,
        radius_m,
        len(seen),
        len(operational),
    )
    return operational


def _parse_place(p: dict) -> PlaceCandidate | None:
    place_id = p.get("id")
    if not place_id:
        return None
    display = p.get("displayName") or {}
    name = display.get("text") if isinstance(display, dict) else None
    if not name:
        return None
    location = p.get("location") or {}
    return PlaceCandidate(
        place_id=place_id,
        name=name,
        address=p.get("formattedAddress"),
        lat=_safe_float(location.get("latitude")),
        lng=_safe_float(location.get("longitude")),
        website=p.get("websiteUri"),
        phone=p.get("nationalPhoneNumber"),
        business_status=p.get("businessStatus"),
        rating=_safe_float(p.get("rating")),
        review_count=_safe_int(p.get("userRatingCount")),
    )


def _build_location_bias(center: tuple[float, float], radius_m: int) -> dict:
    """Circle bias when within Google's 50km cap; otherwise rectangle that
    circumscribes the desired circle."""
    lat, lng = center
    if radius_m <= PLACES_CIRCLE_MAX_M:
        return {
            "circle": {
                "center": {"latitude": lat, "longitude": lng},
                "radius": float(radius_m),
            }
        }

    delta_lat = radius_m / _METERS_PER_DEG_LAT
    cos_lat = math.cos(math.radians(lat)) or 1e-6  # avoid div-by-zero at the poles
    delta_lng = radius_m / (_METERS_PER_DEG_LAT * cos_lat)
    return {
        "rectangle": {
            "low": {"latitude": lat - delta_lat, "longitude": lng - delta_lng},
            "high": {"latitude": lat + delta_lat, "longitude": lng + delta_lng},
        }
    }


def _safe_float(v) -> float | None:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _safe_int(v) -> int | None:
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None
