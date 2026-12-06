"""Geocoding through Nominatim (OpenStreetMap). Free, no API key, 1 req/s policy."""
import hashlib
import re
from dataclasses import asdict, dataclass

import requests
from django.conf import settings
from django.core.cache import cache

from api.errors import GeocodingError, UpstreamError

_COORDS = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")
CACHE_SECONDS = 24 * 3600


@dataclass(frozen=True)
class Place:
    label: str
    lat: float
    lng: float

    def as_dict(self):
        return asdict(self)

    @property
    def lnglat(self):
        return [self.lng, self.lat]


def _search(query: str, limit: int) -> list[Place]:
    # Hash the query: raw text may contain spaces/control chars that are illegal in cache keys.
    digest = hashlib.sha1(query.strip().lower().encode("utf-8")).hexdigest()
    key = f"geocode:{limit}:{digest}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    try:
        resp = requests.get(
            settings.NOMINATIM_URL,
            params={
                "q": query,
                "format": "jsonv2",
                "limit": limit,
                "countrycodes": settings.GEOCODE_COUNTRIES,
            },
            headers={"User-Agent": settings.HTTP_USER_AGENT},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
    except (requests.RequestException, ValueError) as exc:
        raise UpstreamError(f"Geocoding service unavailable: {exc}") from exc
    places = [
        Place(label=r["display_name"], lat=float(r["lat"]), lng=float(r["lon"])) for r in data
    ]
    cache.set(key, places, CACHE_SECONDS)
    return places


def geocode(query: str) -> Place:
    """Resolve free text (or a literal "lat,lng") to a single place."""
    m = _COORDS.match(query)
    if m:
        lat, lng = float(m.group(1)), float(m.group(2))
        if not (-90 <= lat <= 90 and -180 <= lng <= 180):
            raise GeocodingError(f"Invalid coordinates: {query!r}")
        return Place(label=f"{lat:.4f}, {lng:.4f}", lat=lat, lng=lng)
    places = _search(query, 1)
    if not places:
        raise GeocodingError(f"Could not find a location for {query!r}.")
    return places[0]


def suggest(query: str, limit: int = 5) -> list[Place]:
    if len(query.strip()) < 3:
        return []
    return _search(query, limit)
