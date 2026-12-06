# Backend: Weather-Aware Truck Routing API

Django 6 + Django REST Framework API for a weather-aware truck routing app. Given an origin, destination, departure time and load weight, it returns up to three routes, samples the weather along each one at the **estimated arrival time at every checkpoint**, classifies the risk and ranks the routes from safest to riskiest. It also builds a 48 h forecast heatmap for the map client.

The API is stateless (no models). External services are free and need no API keys: **OSRM** (routing and nearest-road snapping), **Open-Meteo** (hourly forecast) and **Nominatim** (geocoding and reverse geocoding).

The React client lives in a separate repository (`frontend/`). This first version only supports locations inside the United States.

## Run locally

Python 3.12+:

```bash
python -m venv .env
.env\Scripts\activate              # macOS/Linux: source .env/bin/activate
pip install -r requirements.txt
cp config.env.example config.env   # set HTTP_USER_AGENT with your contact
python manage.py test api
python manage.py runserver         # http://localhost:8000
```

## Endpoints

Base path `/api`.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/health/` | Liveness check |
| GET | `/geocode/?q=dallas` | Place autocomplete, `{ results: [{ label, lat, lng }] }` (60/min) |
| GET | `/geocode/reverse/?lat=&lng=` | Name the place at a map click and snap it to the nearest road, `{ label, lat, lng }` (60/min) |
| POST | `/routes/` | Plan and rank routes (20/min) |

`POST /routes/` takes `origin`, `destination` (free text or a literal `"lat,lng"`), `departure` (ISO 8601, at most 10 days ahead), `load_lb` and an optional `interval_mi` (10, 25 or 50).

`GET /geocode/reverse/` answers:

| Status | When |
| --- | --- |
| 200 | Place found inside a supported country |
| 400 | `lat` / `lng` missing or not numbers |
| 404 | Nothing at that point (open sea, uninhabited area) or coordinates out of range |
| 422 | Outside `GEOCODE_COUNTRIES`; body `{ "detail": "...", "code": "outside_supported_area" }` |

The country is checked on the point as clicked, before it is snapped to a road. If OSRM cannot snap the point, the clicked coordinates are returned. A literal `"lat,lng"` sent to `/routes/` gets the same country check but is not snapped again.

Validation errors use the DRF shape `{ field: ["msg"] }`; domain errors return `{ "detail": "..." }` and, when the client may need to branch on them, a `code`.

## Risk rules

Each checkpoint takes the worst of wind, rain and snow, then load rules apply: wind of 55 mph or more is No Travel for any load; 45-54 mph with more than 30,000 lb is No Travel; 35-44 mph with more than 40,000 lb is at least Severe. Routes are ranked by fewest Severe miles, then High miles, then mileage-weighted average risk, then shortest time. Thresholds are in `api/services/risk.py`, ranking in `api/services/planner.py`.

## Layout

```
api/
  views.py, urls.py, serializers.py, errors.py
  services/
    geocoding.py   Nominatim search and reverse geocoding, country check
    routing.py     OSRM routes, alternatives and nearest-road snapping
    weather.py     batched Open-Meteo forecasts, read at the ETA
    planner.py     checkpoints, ranking and heatmap
    risk.py        thresholds and load rules
    geo.py         distance, interpolation and route slicing
  tests.py
config/            Django settings and urls
```

## Environment variables

Set in `config.env` (see `config.env.example`): `DJANGO_SECRET_KEY`, `DJANGO_DEBUG`, `DJANGO_ALLOWED_HOSTS`, `CORS_ALLOWED_ORIGINS`, `CORS_ALLOWED_ORIGIN_REGEXES`, `OSRM_BASE_URL`, `HTTP_USER_AGENT`, `GEOCODE_COUNTRIES`, `NOMINATIM_URL`, `NOMINATIM_REVERSE_URL`, `CHECKPOINT_INTERVAL_MI`, `TRUCK_DURATION_FACTOR`.

With `DJANGO_DEBUG=false` the app refuses to start without `DJANGO_SECRET_KEY`. Nominatim's usage policy requires an identifying `User-Agent`, so set `HTTP_USER_AGENT` before using it for real.
