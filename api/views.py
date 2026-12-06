from rest_framework.response import Response
from rest_framework.views import APIView

from api.errors import ApiError
from api.serializers import RouteRequestSerializer
from api.services import geocoding
from api.services.planner import plan_trip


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
            return Response({"detail": str(exc)}, status=exc.status)
        return Response(result)


class GeocodeView(APIView):
    """Autocomplete helper: GET /api/geocode/?q=denv"""

    throttle_scope = "geocode"

    def get(self, request):
        try:
            places = geocoding.suggest(request.query_params.get("q", ""))
        except ApiError as exc:
            return Response({"detail": str(exc)}, status=exc.status)
        return Response({"results": [p.as_dict() for p in places]})
