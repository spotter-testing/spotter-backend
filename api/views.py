from rest_framework.response import Response
from rest_framework.views import APIView

from api.errors import ApiError
from api.serializers import RouteRequestSerializer
from api.services import geocoding
from api.services.planner import plan_trip


def error_response(exc: ApiError) -> Response:
    body = {"detail": str(exc)}
    if exc.code:
        body["code"] = exc.code
    return Response(body, status=exc.status)


class HealthView(APIView):
    throttle_classes = []

    def get(self, request):
        return Response({"status": "ok"})


class RoutePlanView(APIView):
    throttle_scope = "routes"

    def post(self, request):
        ser = RouteRequestSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        try:
            result = plan_trip(
                d["origin"],
                d["destination"],
                d["departure"],
                d["load_lb"],
                interval_mi=d.get("interval_mi"),
            )
        except ApiError as exc:
            return error_response(exc)
        return Response(result)


class GeocodeView(APIView):
    """Autocomplete helper: GET /api/geocode/?q=denv"""

    throttle_scope = "geocode"

    def get(self, request):
        try:
            places = geocoding.suggest(request.query_params.get("q", ""))
        except ApiError as exc:
            return error_response(exc)
        return Response({"results": [p.as_dict() for p in places]})


class ReverseGeocodeView(APIView):
    """Map-click helper: GET /api/geocode/reverse/?lat=35.2&lng=-101.8"""

    throttle_scope = "geocode"

    def get(self, request):
        try:
            lat = float(request.query_params["lat"])
            lng = float(request.query_params["lng"])
        except (KeyError, ValueError):
            return Response({"detail": "lat and lng must be numbers."}, status=400)
        try:
            place = geocoding.reverse_geocode(lat, lng)
        except ApiError as exc:
            return error_response(exc)
        return Response(place.as_dict())
