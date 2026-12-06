"""Small geodesy helpers. Coordinates are always [lng, lat] (GeoJSON order)."""
import math
from bisect import bisect_left, bisect_right

EARTH_RADIUS_MI = 3958.7613


def haversine_mi(a, b) -> float:
    lng1, lat1 = a
    lng2, lat2 = b
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = p2 - p1
    dlam = math.radians(lng2 - lng1)
    h = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlam / 2) ** 2
    return 2 * EARTH_RADIUS_MI * math.asin(min(1.0, math.sqrt(h)))


def cumulative_miles(coords) -> list[float]:
    cum = [0.0]
    for i in range(1, len(coords)):
        cum.append(cum[-1] + haversine_mi(coords[i - 1], coords[i]))
    return cum


def scale_to(cum: list[float], total: float) -> list[float]:
    """Rescale cumulative distances so the last value equals `total` (the router's distance)."""
    factor = total / cum[-1] if cum[-1] else 1.0
    return [c * factor for c in cum]


def point_at_mile(coords, cum, mile: float) -> list[float]:
    mile = min(max(mile, 0.0), cum[-1])
    i = bisect_right(cum, mile)  # first index whose cumulative distance is > mile
    if i >= len(cum):
        return list(coords[-1])
    if i == 0:
        return list(coords[0])
    a, b = coords[i - 1], coords[i]
    span = cum[i] - cum[i - 1]
    t = (mile - cum[i - 1]) / span if span else 0.0
    return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t]


def slice_miles(coords, cum, start: float, end: float) -> list[list[float]]:
    """Polyline between two mile markers (inclusive of interpolated endpoints)."""
    out = [point_at_mile(coords, cum, start)]
    lo = bisect_right(cum, start)
    hi = bisect_left(cum, end)
    out.extend(list(c) for c in coords[lo:hi])
    out.append(point_at_mile(coords, cum, end))
    return out


def decimate(coords, min_mi: float):
    """Drop points closer than `min_mi` to the previous kept point (keeps first and last)."""
    if len(coords) <= 2:
        return [list(c) for c in coords]
    kept = [list(coords[0])]
    for c in coords[1:-1]:
        if haversine_mi(kept[-1], c) >= min_mi:
            kept.append(list(c))
    kept.append(list(coords[-1]))
    return kept


def bearing_deg(a, b) -> float:
    lng1, lat1 = math.radians(a[0]), math.radians(a[1])
    lng2, lat2 = math.radians(b[0]), math.radians(b[1])
    y = math.sin(lng2 - lng1) * math.cos(lat2)
    x = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(lng2 - lng1)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def destination_point(origin, bearing: float, miles: float) -> list[float]:
    lng1, lat1 = math.radians(origin[0]), math.radians(origin[1])
    brg = math.radians(bearing)
    d = miles / EARTH_RADIUS_MI
    lat2 = math.asin(math.sin(lat1) * math.cos(d) + math.cos(lat1) * math.sin(d) * math.cos(brg))
    lng2 = lng1 + math.atan2(
        math.sin(brg) * math.sin(d) * math.cos(lat1), math.cos(d) - math.sin(lat1) * math.sin(lat2)
    )
    return [(math.degrees(lng2) + 540) % 360 - 180, math.degrees(lat2)]
