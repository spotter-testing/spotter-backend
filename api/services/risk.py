"""
Weather risk classification — the core business rules of the challenge.

Thresholds (lower bound inclusive; the top band is exclusive for wind and
exclusive-above for rain/snow, exactly as the spec's table is worded):

    Condition   Low      Moderate   High       Severe     No Travel
    Wind mph    <25      25–34      35–44      45–54      >=55
    Rain in/hr  <0.10    0.10–0.25  0.25–0.50  0.50–1.00  >1.00
    Snow in/hr  <0.5     0.5–1.0    1.0–2.0    2.0–3.0    >3.0

Load rules:
    * wind >= 55 mph                  -> No Travel for any load
    * wind 45–54 mph and load > 30k lb -> No Travel
    * wind 35–44 mph and load > 40k lb -> at least Severe
"""
from dataclasses import dataclass

RISK_LEVELS = ["low", "moderate", "high", "severe", "no_travel"]
RISK_LABELS = {
    "low": "Low",
    "moderate": "Moderate",
    "high": "High",
    "severe": "Severe",
    "no_travel": "No Travel",
}

WIND_BANDS = (25, 35, 45, 55)
RAIN_BANDS = (0.10, 0.25, 0.50, 1.00)
SNOW_BANDS = (0.5, 1.0, 2.0, 3.0)


def wind_level(mph: float) -> int:
    if mph >= WIND_BANDS[3]:
        return 4
    return _band(mph, WIND_BANDS)


def rain_level(in_per_hr: float) -> int:
    if in_per_hr > RAIN_BANDS[3]:
        return 4
    return _band(in_per_hr, RAIN_BANDS)


def snow_level(in_per_hr: float) -> int:
    if in_per_hr > SNOW_BANDS[3]:
        return 4
    return _band(in_per_hr, SNOW_BANDS)


def _band(value: float, bands) -> int:
    """0..3 for the four lower bands (the caller handles the No Travel band)."""
    if value >= bands[2]:
        return 3
    if value >= bands[1]:
        return 2
    if value >= bands[0]:
        return 1
    return 0


@dataclass(frozen=True)
class Assessment:
    level: int
    risk: str
    reason: str


def assess(wind_mph: float, rain_in_hr: float, snow_in_hr: float, load_lb: float) -> Assessment:
    levels = [
        (wind_level(wind_mph), f"Wind {wind_mph:g} mph"),
        (rain_level(rain_in_hr), f"Rain {rain_in_hr:g} in/hr"),
        (snow_level(snow_in_hr), f"Snow {snow_in_hr:g} in/hr"),
    ]
    level, driver = max(levels, key=lambda x: x[0])  # first of equals wins: wind, rain, snow
    load_applied = False

    if wind_mph >= WIND_BANDS[3]:
        level = 4  # any load
    elif wind_mph >= WIND_BANDS[2] and load_lb > 30_000:
        if level < 4:
            level, driver, load_applied = 4, f"Wind {wind_mph:g} mph", True
    elif wind_mph >= WIND_BANDS[1] and load_lb > 40_000:
        if level < 3:
            level, driver, load_applied = 3, f"Wind {wind_mph:g} mph", True

    risk = RISK_LEVELS[level]
    if level == 0:
        return Assessment(0, risk, "All conditions below thresholds → Low")
    load_note = f" + load {int(load_lb):,} lb" if load_applied else ""
    return Assessment(level, risk, f"{driver}{load_note} → {RISK_LABELS[risk]}")
