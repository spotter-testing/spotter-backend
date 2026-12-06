from datetime import timedelta

from django.utils import timezone
from rest_framework import serializers


CHECKPOINT_INTERVALS = (10, 25, 50)  # miles between weather samples (spec)


class RouteRequestSerializer(serializers.Serializer):
    origin = serializers.CharField(max_length=200)
    destination = serializers.CharField(max_length=200)
    departure = serializers.DateTimeField()
    load_lb = serializers.IntegerField(min_value=1, max_value=200_000)
    # Optional: falls back to the server default (CHECKPOINT_INTERVAL_MI).
    interval_mi = serializers.ChoiceField(choices=CHECKPOINT_INTERVALS, required=False)

    def validate_departure(self, value):
        # Open-Meteo forecasts reach ~16 days ahead; the heatmap needs 48 h past departure.
        now = timezone.now()
        if value < now - timedelta(days=3):
            raise serializers.ValidationError("Departure cannot be more than 3 days in the past.")
        if value > now + timedelta(days=10):
            raise serializers.ValidationError("Departure must be within the next 10 days.")
        return value
