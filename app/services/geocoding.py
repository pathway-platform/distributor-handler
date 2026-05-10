from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx

from app.config import GEOCODE_TIMEOUT_S, get_settings


logger = logging.getLogger(__name__)


class GeocodingError(Exception):
    """Raised when an address cannot be geocoded."""


@dataclass
class GeocodeResult:
    lat: float
    lng: float
    city: str | None
    state: str | None
    formatted_address: str | None


GEOCODE_URL = "https://maps.googleapis.com/maps/api/geocode/json"


async def geocode_address(address: str) -> GeocodeResult:
    settings = get_settings()
    if not settings.google_maps_api_key:
        raise GeocodingError("GOOGLE_MAPS_API_KEY is not configured")

    params = {"address": address, "key": settings.google_maps_api_key}
    try:
        async with httpx.AsyncClient(timeout=GEOCODE_TIMEOUT_S) as client:
            resp = await client.get(GEOCODE_URL, params=params)
            resp.raise_for_status()
            data = resp.json()
    except httpx.HTTPError as e:
        logger.warning("geocode HTTP error for address=%r: %s", address, e)
        raise GeocodingError(f"Geocoding HTTP error: {e}") from e

    status = data.get("status")
    results = data.get("results") or []
    if status != "OK" or not results:
        logger.info("geocode returned status=%s for address=%r", status, address)
        raise GeocodingError(f"Geocoding failed (status={status})")

    top = results[0]
    loc = top["geometry"]["location"]
    city, state = _extract_city_state(top.get("address_components", []))
    return GeocodeResult(
        lat=float(loc["lat"]),
        lng=float(loc["lng"]),
        city=city,
        state=state,
        formatted_address=top.get("formatted_address"),
    )


def _extract_city_state(components: list[dict]) -> tuple[str | None, str | None]:
    city: str | None = None
    state: str | None = None
    for c in components:
        types = c.get("types") or []
        if "locality" in types and not city:
            city = c.get("long_name")
        elif "postal_town" in types and not city:
            city = c.get("long_name")
        elif "administrative_area_level_2" in types and not city:
            city = c.get("long_name")
        if "administrative_area_level_1" in types and not state:
            state = c.get("short_name") or c.get("long_name")
    return city, state
