"""Geocoding through Nominatim (OpenStreetMap). Free, no API key, 1 req/s policy."""
import hashlib
import re
from dataclasses import asdict, dataclass

import requests
from django.conf import settings
from django.core.cache import cache

from api.errors import GeocodingError, OutsideSupportedAreaError, UpstreamError
from api.services.routing import snap_to_road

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


def reverse_geocode(lat: float, lng: float, snap: bool = True) -> Place:
    """
    Name the place at (lat, lng) and make sure it is inside a supported country.

    The country is checked on the point as given. With `snap` the returned
    coordinates are moved to the nearest drivable road, so the marker and the
    route start agree. Raises OutsideSupportedAreaError outside GEOCODE_COUNTRIES.
    """
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        raise GeocodingError(f"Invalid coordinates: {lat}, {lng}")

    key = f"revgeo:{int(snap)}:{lat:.4f}:{lng:.4f}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    try:
        resp = requests.get(
            settings.NOMINATIM_REVERSE_URL,
            params={
                "lat": lat,
                "lon": lng,
                "format": "jsonv2",
                "zoom": 10,  # city level: short, readable labels
                "addressdetails": 1,
            },
            headers={"User-Agent": settings.HTTP_USER_AGENT},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
    except (requests.RequestException, ValueError) as exc:
        raise UpstreamError(f"Geocoding service unavailable: {exc}") from exc

    if "error" in data:  # open sea, uninhabited areas...
        raise GeocodingError("No place found at that location.")

    country = (data.get("address") or {}).get("country_code", "").lower()
    allowed = {c.strip().lower() for c in settings.GEOCODE_COUNTRIES.split(",") if c.strip()}
    if country not in allowed:
        raise OutsideSupportedAreaError(
            "This first version only supports locations inside the United States."
        )

    point_lng, point_lat = snap_to_road(lng, lat) if snap else (lng, lat)
    place = Place(label=data["display_name"], lat=point_lat, lng=point_lng)
    cache.set(key, place, CACHE_SECONDS)
    return place


def geocode(query: str) -> Place:
    """Resolve free text (or a literal "lat,lng") to a single place."""
    m = _COORDS.match(query)
    if m:
        return reverse_geocode(float(m.group(1)), float(m.group(2)), snap=False)
    places = _search(query, 1)
    if not places:
        raise GeocodingError(f"Could not find a location for {query!r}.")
    return places[0]


def suggest(query: str, limit: int = 5) -> list[Place]:
    if len(query.strip()) < 3:
        return []
    return _search(query, limit)
