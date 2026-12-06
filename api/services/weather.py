"""
Hourly weather from Open-Meteo (free, no API key).

All requests are in UTC, wind in mph and precipitation in inches, so hourly
values are directly comparable to the in/hr thresholds of the risk table.
Many points are fetched per HTTP request and results are cached per grid cell.
"""
import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone

import requests
from django.conf import settings
from django.core.cache import cache

from api.errors import UpstreamError, WeatherError

CHUNK = 50
CACHE_SECONDS = 3600
HOURLY_VARS = "wind_speed_10m,rain,showers,snowfall"


def point_key(lat: float, lng: float) -> tuple[float, float]:
    """Open-Meteo's grid is ~11 km, so 2 decimals loses nothing and improves cache hits."""
    return round(lat, 2), round(lng, 2)


@dataclass
class Forecast:
    start: datetime  # first hour (UTC)
    wind_mph: list[float]
    rain_in: list[float]
    snow_in: list[float]

    def _index(self, hours: int) -> int:
        return min(max(hours, 0), len(self.wind_mph) - 1)

    def at(self, when: datetime) -> tuple[float, float, float]:
        """
        (wind mph, rain in/hr, snow in/hr) expected at `when`.

        Open-Meteo wind is an instantaneous value, so the nearest hourly sample is
        used. Rain and snow are accumulations over the *preceding* hour, so the
        sample that covers `when` is the next full hour (14:20 -> the 15:00 value,
        which describes 14:00-15:00).
        """
        hours = round((when - self.start).total_seconds() / 3600, 6)
        wind_i = self._index(round(hours))
        precip_i = self._index(math.ceil(hours))
        return self.wind_mph[wind_i], self.rain_in[precip_i], self.snow_in[precip_i]


def _num(values):
    return [float(v) if v is not None else 0.0 for v in values]


def _fetch_chunk(points, start_date: str, end_date: str) -> list[Forecast]:
    try:
        resp = requests.get(
            settings.OPEN_METEO_URL,
            params={
                "latitude": ",".join(str(p[0]) for p in points),
                "longitude": ",".join(str(p[1]) for p in points),
                "hourly": HOURLY_VARS,
                "wind_speed_unit": "mph",
                "precipitation_unit": "inch",
                "timezone": "UTC",
                "start_date": start_date,
                "end_date": end_date,
            },
            headers={"User-Agent": settings.HTTP_USER_AGENT},
            timeout=30,
        )
        data = resp.json()
    except (requests.RequestException, ValueError) as exc:
        raise UpstreamError(f"Weather service unavailable: {exc}") from exc

    if resp.status_code != 200:
        raise WeatherError(f"Weather service error: {data.get('reason', resp.status_code)}")

    items = data if isinstance(data, list) else [data]
    out = []
    for item in items:
        h = item["hourly"]
        start = datetime.fromisoformat(h["time"][0]).replace(tzinfo=timezone.utc)
        rain = [r + s for r, s in zip(_num(h["rain"]), _num(h["showers"]))]
        out.append(Forecast(start, _num(h["wind_speed_10m"]), rain, _num(h["snowfall"])))
    return out


def fetch_forecasts(points, start: datetime, end: datetime) -> dict:
    """
    `points` is an iterable of (lat, lng). Returns {point_key: Forecast} covering
    the UTC dates of [start, end].
    """
    start_date = start.astimezone(timezone.utc).date().isoformat()
    end_date = end.astimezone(timezone.utc).date().isoformat()

    result, missing = {}, []
    for lat, lng in {point_key(lat, lng) for lat, lng in points}:
        cached = cache.get(f"wx:{lat}:{lng}:{start_date}:{end_date}")
        if cached is not None:
            result[(lat, lng)] = cached
        else:
            missing.append((lat, lng))

    chunks = [missing[i : i + CHUNK] for i in range(0, len(missing), CHUNK)]
    if chunks:
        with ThreadPoolExecutor(max_workers=4) as pool:
            fetched = list(pool.map(lambda c: _fetch_chunk(c, start_date, end_date), chunks))
        for chunk, forecasts in zip(chunks, fetched):
            for (lat, lng), fc in zip(chunk, forecasts):
                result[(lat, lng)] = fc
                cache.set(f"wx:{lat}:{lng}:{start_date}:{end_date}", fc, CACHE_SECONDS)
    return result
