from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.test import SimpleTestCase
from django.utils import timezone as dj_timezone
from rest_framework.test import APIClient

from api.errors import RoutingError
from api.services import geo
from api.services.geocoding import Place
from api.services.planner import checkpoint_miles, plan_trip
from api.services.risk import assess, rain_level, snow_level, wind_level
from api.services.routing import RawRoute
from api.services.weather import Forecast, point_key


class RiskThresholdTests(SimpleTestCase):
    def test_wind_bands(self):
        cases = {0: 0, 24.9: 0, 25: 1, 34.9: 1, 35: 2, 44.9: 2, 45: 3, 54.9: 3, 55: 4, 80: 4}
        for mph, level in cases.items():
            self.assertEqual(wind_level(mph), level, mph)

    def test_rain_bands(self):
        cases = {0.09: 0, 0.10: 1, 0.24: 1, 0.25: 2, 0.49: 2, 0.50: 3, 1.00: 3, 1.01: 4}
        for v, level in cases.items():
            self.assertEqual(rain_level(v), level, v)

    def test_snow_bands(self):
        cases = {0.4: 0, 0.5: 1, 0.99: 1, 1.0: 2, 1.99: 2, 2.0: 3, 3.0: 3, 3.01: 4}
        for v, level in cases.items():
            self.assertEqual(snow_level(v), level, v)


class LoadRuleTests(SimpleTestCase):
    def test_55_mph_is_no_travel_for_any_load(self):
        self.assertEqual(assess(55, 0, 0, 1_000).risk, "no_travel")

    def test_45_to_54_with_heavy_load_is_no_travel(self):
        a = assess(48, 0, 0, 30_001)
        self.assertEqual(a.risk, "no_travel")
        self.assertIn("load 30,001 lb", a.reason)

    def test_45_to_54_with_30k_or_less_stays_severe(self):
        self.assertEqual(assess(48, 0, 0, 30_000).risk, "severe")

    def test_35_to_44_over_40k_is_severe(self):
        a = assess(41, 0, 0, 45_000)
        self.assertEqual(a.risk, "severe")
        self.assertEqual(a.reason, "Wind 41 mph + load 45,000 lb → Severe")

    def test_35_to_44_at_40k_is_high(self):
        self.assertEqual(assess(41, 0, 0, 40_000).risk, "high")

    def test_worst_condition_wins(self):
        self.assertEqual(assess(10, 0.6, 0.1, 10_000).risk, "severe")
        self.assertEqual(assess(10, 0.0, 3.5, 10_000).risk, "no_travel")

    def test_calm_is_low(self):
        self.assertEqual(assess(10, 0, 0, 80_000).risk, "low")

    def test_load_rule_never_downgrades_a_worse_condition(self):
        # 41 mph + heavy load only *raises* to Severe; it must not lower these.
        self.assertEqual(assess(41, 0, 3.5, 45_000).risk, "no_travel")  # snow > 3 in/hr
        self.assertEqual(assess(41, 1.5, 0, 45_000).risk, "no_travel")  # rain > 1 in/hr
        self.assertEqual(assess(41, 0.6, 0, 45_000).risk, "severe")

    def test_load_rule_boundaries(self):
        self.assertEqual(assess(44.9, 0, 0, 40_001).risk, "severe")
        self.assertEqual(assess(34.9, 0, 0, 80_000).risk, "moderate")  # below 35 mph: no load rule
        self.assertEqual(assess(54.9, 0, 0, 30_001).risk, "no_travel")


class ForecastAlignmentTests(SimpleTestCase):
    """Open-Meteo: wind is instantaneous, rain/snow are totals of the *preceding* hour."""

    def setUp(self):
        self.start = datetime(2026, 12, 7, 0, 0, tzinfo=timezone.utc)
        self.fc = Forecast(
            self.start,
            wind_mph=[10, 20, 30, 40],
            rain_in=[0.0, 0.1, 0.2, 0.3],
            snow_in=[0.0, 0.5, 1.0, 1.5],
        )

    def test_exact_hour_uses_that_hours_sample(self):
        self.assertEqual(self.fc.at(self.start + timedelta(hours=2)), (30, 0.2, 1.0))

    def test_wind_rounds_to_nearest_hour_precip_uses_covering_hour(self):
        # 01:20 -> wind from 01:00, but rain/snow from the 02:00 sample (covers 01:00-02:00).
        self.assertEqual(self.fc.at(self.start + timedelta(hours=1, minutes=20)), (20, 0.2, 1.0))
        # 01:40 -> wind from 02:00 (nearest), precipitation from 02:00 as well.
        self.assertEqual(self.fc.at(self.start + timedelta(hours=1, minutes=40)), (30, 0.2, 1.0))

    def test_out_of_range_times_are_clamped(self):
        self.assertEqual(self.fc.at(self.start - timedelta(hours=5)), (10, 0.0, 0.0))
        self.assertEqual(self.fc.at(self.start + timedelta(hours=99)), (40, 0.3, 1.5))


class GeoTests(SimpleTestCase):
    def test_haversine_dallas_denver(self):
        d = geo.haversine_mi([-96.797, 32.777], [-104.99, 39.74])
        self.assertAlmostEqual(d, 660, delta=15)

    def test_point_and_slice(self):
        coords = [[0, 0], [0, 1], [0, 2]]
        cum = geo.cumulative_miles(coords)
        mid = geo.point_at_mile(coords, cum, cum[-1] / 2)
        self.assertAlmostEqual(mid[1], 1.0, places=5)
        part = geo.slice_miles(coords, cum, cum[-1] * 0.25, cum[-1] * 0.75)
        self.assertEqual(len(part), 3)  # start, the vertex at lat 1, end

    def test_checkpoint_miles_end_at_destination(self):
        self.assertEqual(checkpoint_miles(102, 25), [0, 25, 50, 75, 102])
        self.assertEqual(checkpoint_miles(100, 25), [0, 25, 50, 75, 100])


def _line(lat, lng_from=-100.0, lng_to=-98.2, n=11):
    return [[lng_from + (lng_to - lng_from) * i / (n - 1), lat] for i in range(n)]


class PlanTripTests(SimpleTestCase):
    def setUp(self):
        self.departure = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)

    def _forecasts(self, points, start, end):
        # Wind 50 mph south of lat 35.5 (Severe), calm elsewhere.
        out = {}
        for lat, lng in points:
            wind = 50 if lat < 35.5 else 10
            out[point_key(lat, lng)] = Forecast(
                self.departure, [wind] * 100, [0.0] * 100, [0.0] * 100
            )
        return out

    def test_recommends_route_with_least_severe_miles(self):
        raw = [
            RawRoute(_line(35.0), 102, 120, "via I-35"),  # stormy, but faster
            RawRoute(_line(36.0), 104, 130, "via I-40"),  # calm, slower
        ]
        with (
            patch("api.services.planner.geocode", side_effect=[
                Place("A", 35.0, -100.0), Place("B", 35.0, -98.2)]),
            patch("api.services.planner.fetch_route_options", return_value=raw),
            patch("api.services.planner.fetch_forecasts", side_effect=self._forecasts),
        ):
            result = plan_trip("A", "B", self.departure, 20_000)

        best, other = result["routes"]
        self.assertTrue(best["recommended"])
        self.assertFalse(other["recommended"])
        self.assertEqual(best["name"], "via I-40")
        self.assertEqual(best["milesByRisk"]["severe"], 0)
        self.assertGreater(other["milesByRisk"]["severe"], 100)
        self.assertEqual(best["checkpoints"][0]["mile"], 0)
        self.assertEqual(best["checkpoints"][-1]["mile"], 104)
        self.assertEqual(len(best["segments"]), len(best["checkpoints"]) - 1)

        heat = result["heatmap"]["features"]
        # Interpolated every ~10 mi, so denser than the 25 mi checkpoints.
        self.assertGreater(len(heat), len(best["checkpoints"]) + len(other["checkpoints"]))
        self.assertEqual({f"w{h}" for h in range(49)}, set(heat[0]["properties"]))
        self.assertEqual(result["intervalMi"], 25)

    def test_heatmap_weights_follow_risk(self):
        raw = [
            RawRoute(_line(35.0), 102, 120, "stormy"),  # 50 mph -> Severe -> weight 0.8
            RawRoute(_line(36.0), 104, 130, "calm"),  # 10 mph -> Low -> weight 0.05
        ]
        with (
            patch("api.services.planner.geocode", return_value=Place("A", 35, -100)),
            patch("api.services.planner.fetch_route_options", return_value=raw),
            patch("api.services.planner.fetch_forecasts", side_effect=self._forecasts),
        ):
            result = plan_trip("A", "B", self.departure, 20_000)
        weights = {}
        for f in result["heatmap"]["features"]:
            weights.setdefault(round(f["geometry"]["coordinates"][1]), set()).add(
                f["properties"]["w0"]
            )
        self.assertEqual(weights[35], {0.8})
        self.assertEqual(weights[36], {0.05})

    def test_interval_option_changes_checkpoint_count(self):
        raw = [RawRoute(_line(36.0), 102, 120, "r")]
        counts = {}
        for interval in (10, 25, 50):
            with (
                patch("api.services.planner.geocode", return_value=Place("A", 36, -100)),
                patch("api.services.planner.fetch_route_options", return_value=raw),
                patch("api.services.planner.fetch_forecasts", side_effect=self._forecasts),
            ):
                result = plan_trip("A", "B", self.departure, 20_000, interval_mi=interval)
            self.assertEqual(result["intervalMi"], interval)
            counts[interval] = len(result["routes"][0]["checkpoints"])
        self.assertGreater(counts[10], counts[25])
        self.assertGreater(counts[25], counts[50])

    def test_etas_follow_the_trucks_progress(self):
        raw = [RawRoute(_line(36.0), 100, 120, "r")]
        with (
            patch("api.services.planner.geocode", return_value=Place("A", 36, -100)),
            patch("api.services.planner.fetch_route_options", return_value=raw),
            patch("api.services.planner.fetch_forecasts", side_effect=self._forecasts),
        ):
            result = plan_trip("A", "B", self.departure, 20_000)
        cps = result["routes"][0]["checkpoints"]
        eta_mid = datetime.fromisoformat(cps[2]["eta"])  # mile 50 of 100 -> half the duration
        self.assertEqual(eta_mid, self.departure + timedelta(minutes=60))


class ApiTests(SimpleTestCase):
    def test_validation_error(self):
        resp = APIClient().post("/api/routes/", {"origin": "A"}, format="json")
        self.assertEqual(resp.status_code, 400)

    def test_domain_error_maps_to_status(self):
        payload = {
            "origin": "A",
            "destination": "B",
            "departure": (dj_timezone.now() + timedelta(hours=2)).isoformat(),
            "load_lb": 42000,
        }
        with patch("api.views.plan_trip", side_effect=RoutingError("no route")):
            resp = APIClient().post("/api/routes/", payload, format="json")
        self.assertEqual(resp.status_code, 422)
        self.assertEqual(resp.json()["detail"], "no route")

    def test_health(self):
        self.assertEqual(APIClient().get("/api/health/").json(), {"status": "ok"})

    def _payload(self, **extra):
        return {
            "origin": "A",
            "destination": "B",
            "departure": (dj_timezone.now() + timedelta(hours=2)).isoformat(),
            "load_lb": 42000,
            **extra,
        }

    def test_interval_must_be_10_25_or_50(self):
        resp = APIClient().post("/api/routes/", self._payload(interval_mi=30), format="json")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("interval_mi", resp.json())

    def test_interval_is_forwarded_to_the_planner(self):
        with patch("api.views.plan_trip", return_value={"routes": []}) as plan:
            resp = APIClient().post("/api/routes/", self._payload(interval_mi=10), format="json")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(plan.call_args.kwargs["interval_mi"], 10)

    def test_departure_window_is_enforced(self):
        far = (dj_timezone.now() + timedelta(days=30)).isoformat()
        resp = APIClient().post("/api/routes/", self._payload(departure=far), format="json")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("departure", resp.json())
