class ApiError(Exception):
    """Base class for errors that map to a clean JSON response."""

    status = 500
    code: str | None = None  # machine-readable reason the client can branch on


class GeocodingError(ApiError):
    status = 404


class OutsideSupportedAreaError(ApiError):
    """The location resolves to a country this version does not support."""

    status = 422
    code = "outside_supported_area"


class RoutingError(ApiError):
    status = 422


class WeatherError(ApiError):
    status = 502


class UpstreamError(ApiError):
    status = 502
