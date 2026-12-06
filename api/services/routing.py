"""
Route generation with the public OSRM demo server (free, no API key).

OSRM only returns a few alternatives, and usually just one for long trips. To
always offer three options we fall back to routing through a via-point placed
beside the primary route's midpoint, keeping only candidates that are genuinely
different from the routes we already have.
"""
from collections import defaultdict
from dataclasses import dataclass

import requests
from django.conf import settings

from api.errors import RoutingError, UpstreamError
from api.services.geo import (
    bearing_deg,
    cumulative_miles,
    destination_point,
    haversine_mi,
    point_at_mile,
    scale_to,
)

METERS_PER_MILE = 1609.344
WANTED_ROUTES = 3


@dataclass
class RawRoute:
    coords: list  # [[lng, lat], ...] full-resolution geometry
    distance_mi: float
    duration_min: float  # already adjusted for trucks
    name: str


def _name_from_steps(legs) -> str:
    dist_by_road = defaultdict(float)
    for leg in legs:
        for step in leg.get("steps", []):
            road = (step.get("ref") or step.get("name") or "").split(";")[0].strip()
            if road:
                dist_by_road[road] += step.get("distance", 0)
    top = sorted(dist_by_road.items(), key=lambda kv: kv[1], reverse=True)[:2]
    return "via " + " / ".join(r for r, _ in top) if top else ""


def _osrm(points, alternatives: bool) -> list[RawRoute]:
    path = ";".join(f"{lng:.6f},{lat:.6f}" for lng, lat in points)
    url = f"{settings.OSRM_BASE_URL}/route/v1/driving/{path}"
    params = {
        "overview": "full",
        "geometries": "geojson",
        "steps": "true",
        "alternatives": "3" if alternatives else "false",
    }
    headers = {"User-Agent": settings.HTTP_USER_AGENT}
    try:
        resp = requests.get(url, params=params, headers=headers, timeout=60)
        if resp.status_code == 400 and alternatives:  # older servers want alternatives=true
            params["alternatives"] = "true"
            resp = requests.get(url, params=params, headers=headers, timeout=60)
        data = resp.json()
    except (requests.RequestException, ValueError) as exc:
        raise UpstreamError(f"Routing service unavailable: {exc}") from exc

    if data.get("code") != "Ok":
        raise RoutingError(data.get("message") or f"No route found ({data.get('code')}).")

    return [
        RawRoute(
            coords=r["geometry"]["coordinates"],
            distance_mi=r["distance"] / METERS_PER_MILE,
            duration_min=r["duration"] / 60 * settings.TRUCK_DURATION_FACTOR,
            name=_name_from_steps(r.get("legs", [])),
        )
        for r in data["routes"]
    ]


def snap_to_road(lng: float, lat: float) -> tuple[float, float]:
    """Nearest drivable road point to (lng, lat); falls back to the input if OSRM can't say."""
    url = f"{settings.OSRM_BASE_URL}/nearest/v1/driving/{lng:.6f},{lat:.6f}"
    try:
        resp = requests.get(
            url,
            params={"number": 1},
            headers={"User-Agent": settings.HTTP_USER_AGENT},
            timeout=15,
        )
        data = resp.json()
        if data.get("code") == "Ok":
            snapped = data["waypoints"][0]["location"]
            return snapped[0], snapped[1]
    except (requests.RequestException, ValueError, KeyError, IndexError):
        pass
    return lng, lat  # routing snaps its endpoints anyway


def _sample(route: RawRoute, step_mi: float):
    cum = scale_to(cumulative_miles(route.coords), route.distance_mi)
    n = max(2, int(route.distance_mi // step_mi) + 1)
    return [point_at_mile(route.coords, cum, i * route.distance_mi / (n - 1)) for i in range(n)]


def _is_distinct(candidate: RawRoute, existing: list[RawRoute], min_share: float) -> bool:
    """True if at least `min_share` of the candidate lies >5 mi away from every existing route."""
    cand_pts = _sample(candidate, 10)
    for other in existing:
        other_pts = _sample(other, 2)
        far = sum(1 for p in cand_pts if min(haversine_mi(p, q) for q in other_pts) > 5)
        if far / len(cand_pts) < min_share:
            return False
    return True


def _via_point(primary: RawRoute, fraction: float, side: int):
    cum = scale_to(cumulative_miles(primary.coords), primary.distance_mi)
    mid = primary.distance_mi * 0.5
    a = point_at_mile(primary.coords, cum, mid - primary.distance_mi * 0.05)
    b = point_at_mile(primary.coords, cum, mid + primary.distance_mi * 0.05)
    heading = bearing_deg(a, b)
    centre = point_at_mile(primary.coords, cum, mid)
    return destination_point(centre, (heading + 90 * side) % 360, primary.distance_mi * fraction)


def fetch_route_options(origin, destination) -> list[RawRoute]:
    """Return up to three distinct routes, fastest first. `origin`/`destination` are [lng, lat]."""
    routes = _osrm([origin, destination], alternatives=True)
    routes.sort(key=lambda r: r.duration_min)
    primary = routes[0]
    accepted = [primary]
    for r in routes[1:]:
        if len(accepted) < WANTED_ROUTES and _is_distinct(r, accepted, 0.10):
            accepted.append(r)

    # Fall back to via-point detours until we have three routes (or run out of attempts).
    for fraction in (0.12, 0.22, 0.35):
        for side in (1, -1):
            if len(accepted) >= WANTED_ROUTES:
                break
            via = _via_point(primary, fraction, side)
            try:
                candidates = _osrm([origin, via, destination], alternatives=False)
            except RoutingError:
                continue
            cand = candidates[0]
            if cand.distance_mi > primary.distance_mi * 1.6:
                continue
            if _is_distinct(cand, accepted, 0.20):
                accepted.append(cand)

    seen_names: set[str] = set()
    for i, r in enumerate(accepted):
        letter = chr(ord("A") + i)
        if not r.name:
            r.name = f"Route {letter}"
        elif r.name in seen_names:  # two routes can share their main highways
            r.name = f"{r.name} (Route {letter})"
        seen_names.add(r.name)
    return accepted
