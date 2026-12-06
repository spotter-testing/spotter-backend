"""
Orchestrates a trip plan: geocode -> routes -> weather at ETA checkpoints ->
risk per checkpoint -> per-route statistics -> recommendation -> heatmap.

The returned dict matches the frontend types (camelCase).
"""
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.conf import settings

from api.services.geo import (
    cumulative_miles,
    decimate,
    point_at_mile,
    scale_to,
    slice_miles,
)
from api.services.geocoding import geocode
from api.services.risk import RISK_LEVELS, assess
from api.services.routing import RawRoute, fetch_route_options
from api.services.weather import fetch_forecasts, point_key

HEAT_HOURS = 48
HEAT_WEIGHTS = [0.05, 0.30, 0.55, 0.80, 1.00]  # per risk level, low -> no travel
GEOMETRY_MIN_SPACING_MI = 0.5
HEAT_STEP_MI = 10  # spacing of interpolated heat points along the corridor


@dataclass
class PlannedRoute:
    id: str
    name: str
    coords: list
    cum: list
    distance_mi: float
    duration_min: float
    miles: list  # checkpoint mile markers
    points: list  # [lng, lat] per checkpoint
    checkpoints: list = field(default_factory=list)
    segments: list = field(default_factory=list)
    miles_by_risk: dict = field(default_factory=lambda: {r: 0.0 for r in RISK_LEVELS})
    avg_risk: float = 0.0

    @property
    def severe_mi(self) -> float:
        """'Severe' miles include No Travel miles (they are strictly worse)."""
        return self.miles_by_risk["severe"] + self.miles_by_risk["no_travel"]

    @property
    def high_mi(self) -> float:
        return self.miles_by_risk["high"]

    @property
    def rank_key(self):
        # Spec: fewest Severe miles, fewest High miles, lowest average risk, shortest time.
        return (round(self.severe_mi, 1), round(self.high_mi, 1), self.avg_risk, self.duration_min)


def checkpoint_miles(total: float, interval: float) -> list[float]:
    miles, m = [], 0.0
    while m < total - interval * 0.2:  # skip a tiny final stub; destination is added below
        miles.append(m)
        m += interval
    miles.append(total)
    return miles


def prepare_route(index: int, raw: RawRoute, interval: float) -> PlannedRoute:
    coords = decimate(raw.coords, GEOMETRY_MIN_SPACING_MI)
    cum = scale_to(cumulative_miles(coords), raw.distance_mi)
    miles = checkpoint_miles(raw.distance_mi, interval)
    points = [point_at_mile(coords, cum, m) for m in miles]
    return PlannedRoute(
        id=f"route-{index + 1}",
        name=raw.name,
        coords=coords,
        cum=cum,
        distance_mi=raw.distance_mi,
        duration_min=raw.duration_min,
        miles=miles,
        points=points,
    )


def evaluate_route(route: PlannedRoute, forecasts: dict, departure: datetime, load_lb: float):
    """Fill checkpoints, colored segments and risk statistics for one route."""
    levels = []
    for i, (mile, pt) in enumerate(zip(route.miles, route.points)):
        eta = departure + timedelta(minutes=route.duration_min * mile / route.distance_mi)
        wind, rain, snow = forecasts[point_key(pt[1], pt[0])].at(eta)  # weather AT THE ETA
        a = assess(wind, rain, snow, load_lb)
        levels.append(a.level)
        route.checkpoints.append(
            {
                "id": f"{route.id}-cp{i}",
                "mile": round(mile),
                "coordinates": [round(pt[0], 5), round(pt[1], 5)],
                "eta": eta.isoformat(),
                "risk": a.risk,
                "windMph": round(wind, 1),
                "rainInHr": round(rain, 2),
                "snowInHr": round(snow, 2),
                "reason": a.reason,
            }
        )

    # Each checkpoint stands for the stretch from its mile marker to the next one.
    weighted = 0.0
    for i in range(len(route.miles) - 1):
        start, end = route.miles[i], route.miles[i + 1]
        risk = RISK_LEVELS[levels[i]]
        route.miles_by_risk[risk] += end - start
        weighted += levels[i] * (end - start)
        route.segments.append(
            {
                "risk": risk,
                "coordinates": [
                    [round(x, 5), round(y, 5)]
                    for x, y in slice_miles(route.coords, route.cum, start, end)
                ],
            }
        )
    route.avg_risk = round(weighted / route.distance_mi, 2) if route.distance_mi else 0.0


def summarize(ranked: list[PlannedRoute]) -> list[str]:
    best, others = ranked[0], ranked[1:]
    out = []
    for r in ranked:
        if r is best:
            if not others:
                out.append("Only one route available")
            elif max(o.severe_mi for o in others) > best.severe_mi + 0.5:
                gap = max(o.severe_mi for o in others) - best.severe_mi
                out.append(f"Avoids up to {gap:.0f} mi of Severe weather")
            elif max(o.high_mi for o in others) > best.high_mi + 0.5:
                gap = max(o.high_mi for o in others) - best.high_mi
                out.append(f"Up to {gap:.0f} fewer High-risk miles")
            elif max(o.avg_risk for o in others) > best.avg_risk:
                out.append("Lowest average weather risk")
            else:
                out.append("Shortest travel time with equal weather risk")
        else:
            extra = round(r.duration_min - best.duration_min)
            out.append(
                f"{r.severe_mi:.0f} mi Severe+, {r.high_mi:.0f} mi High · "
                f"{extra:+d} min vs recommended"
            )
    return out


def hourly_weights(forecast, departure: datetime, load_lb: float) -> list[float]:
    """Heat weight (0-1) for each forecast hour 0..48 after departure at one location."""
    out = []
    for h in range(HEAT_HOURS + 1):
        wind, rain, snow = forecast.at(departure + timedelta(hours=h))
        out.append(HEAT_WEIGHTS[assess(wind, rain, snow, load_lb).level])
    return out


def build_heatmap(routes: list[PlannedRoute], forecasts: dict, departure: datetime, load_lb):
    """
    Heat points along every route's corridor; weights w0..w48 = risk at departure + h hours.

    Weather is only *sampled* at the checkpoints (that is what the risk statistics use).
    For a continuous ribbon instead of isolated blobs, the weights are linearly
    interpolated between consecutive checkpoints every HEAT_STEP_MI miles.
    """
    features, seen = [], set()

    def add(point, props):
        key = point_key(point[1], point[0])
        if key in seen:  # routes sharing a highway would otherwise stack duplicates
            return
        seen.add(key)
        features.append(
            {
                "type": "Feature",
                "properties": props,
                "geometry": {"type": "Point", "coordinates": [round(point[0], 5), round(point[1], 5)]},
            }
        )

    for route in routes:
        weights = [
            hourly_weights(forecasts[point_key(p[1], p[0])], departure, load_lb)
            for p in route.points
        ]
        for i in range(len(route.miles) - 1):
            start, end = route.miles[i], route.miles[i + 1]
            steps = max(1, math.ceil((end - start) / HEAT_STEP_MI))
            for k in range(steps):
                t = k / steps
                point = point_at_mile(route.coords, route.cum, start + (end - start) * t)
                props = {
                    f"w{h}": round(weights[i][h] + (weights[i + 1][h] - weights[i][h]) * t, 3)
                    for h in range(HEAT_HOURS + 1)
                }
                add(point, props)
        add(route.points[-1], {f"w{h}": w for h, w in enumerate(weights[-1])})
    return {"type": "FeatureCollection", "features": features}


def plan_trip(
    origin_q: str,
    destination_q: str,
    departure: datetime,
    load_lb: float,
    interval_mi: int | None = None,
) -> dict:
    origin = geocode(origin_q)
    destination = geocode(destination_q)

    raw_routes = fetch_route_options(origin.lnglat, destination.lnglat)
    interval = interval_mi or settings.CHECKPOINT_INTERVAL_MI
    routes = [prepare_route(i, r, interval) for i, r in enumerate(raw_routes)]

    horizon = max(timedelta(hours=HEAT_HOURS), *(timedelta(minutes=r.duration_min) for r in routes))
    forecasts = fetch_forecasts(
        [(p[1], p[0]) for r in routes for p in r.points],
        start=departure,
        end=departure + horizon + timedelta(hours=1),
    )

    for r in routes:
        evaluate_route(r, forecasts, departure, load_lb)

    ranked = sorted(routes, key=lambda r: r.rank_key)
    summaries = summarize(ranked)

    return {
        "origin": origin.as_dict(),
        "destination": destination.as_dict(),
        "intervalMi": interval,
        "routes": [
            {
                "id": r.id,
                "name": r.name,
                "distanceMi": round(r.distance_mi, 1),
                "durationMin": round(r.duration_min, 1),
                "eta": (departure + timedelta(minutes=r.duration_min)).isoformat(),
                "geometry": [[round(x, 5), round(y, 5)] for x, y in r.coords],
                "checkpoints": r.checkpoints,
                "segments": r.segments,
                "milesByRisk": {k: round(v, 1) for k, v in r.miles_by_risk.items()},
                "avgRisk": r.avg_risk,
                "recommended": r is ranked[0],
                "summary": summaries[i],
            }
            for i, r in enumerate(ranked)
        ],
        "heatmap": build_heatmap(ranked, forecasts, departure, load_lb),
    }
