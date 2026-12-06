class ApiError(Exception):
    """Base class for errors that map to a clean JSON response."""

    status = 500


class GeocodingError(ApiError):
    status = 404


class RoutingError(ApiError):
    status = 422


class WeatherError(ApiError):
    status = 502


class UpstreamError(ApiError):
    status = 502
