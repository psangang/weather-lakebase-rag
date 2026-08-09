"""
Weather API adapter module.

All HTTP calls and response parsing for the Open-Meteo API live here, kept
separate from the MCP tool functions in weather_mcp_server.py, same role as
alpaca_broker.py in the Day 3 reference repo. MCP tool functions should stay
thin wrappers that just call into this module and return the dict as-is.

Open-Meteo needs no API key and no signup, so there is no secrets-management
step for this module (unlike alpaca_broker.py's _secret() pattern).
"""

from __future__ import annotations

import logging
from typing import Any

import requests

logger = logging.getLogger("weather-broker")

_GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
_TIMEOUT = 10

_WEATHER_CODES: dict[int, str] = {
    0: "clear sky",
    1: "mainly clear",
    2: "partly cloudy",
    3: "overcast",
    45: "fog",
    48: "depositing rime fog",
    51: "light drizzle",
    53: "moderate drizzle",
    55: "dense drizzle",
    56: "light freezing drizzle",
    57: "dense freezing drizzle",
    61: "slight rain",
    63: "moderate rain",
    65: "heavy rain",
    66: "light freezing rain",
    67: "heavy freezing rain",
    71: "slight snow fall",
    73: "moderate snow fall",
    75: "heavy snow fall",
    77: "snow grains",
    80: "slight rain showers",
    81: "moderate rain showers",
    82: "violent rain showers",
    85: "slight snow showers",
    86: "heavy snow showers",
    95: "thunderstorm",
    96: "thunderstorm with slight hail",
    99: "thunderstorm with heavy hail",
}


def _describe_code(code: int | None) -> str:
    if code is None:
        return "unknown"
    return _WEATHER_CODES.get(int(code), f"unknown (code {code})")


class WeatherLocationError(ValueError):
    """Raised when a location string can't be resolved to coordinates."""


def geocode_location(location: str) -> dict[str, Any]:
    """
    Resolve a free-text location ("Chicago, IL", "Austin", "94103") to
    coordinates via Open-Meteo's geocoding endpoint.

    Returns: {"name": str, "latitude": float, "longitude": float,
              "country": str, "admin1": str | None}
    Raises: WeatherLocationError if no match is found or the request fails.
    """
    try:
        resp = requests.get(
            _GEOCODING_URL,
            params={"name": location, "count": 1, "language": "en", "format": "json"},
            timeout=_TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json()
    except requests.RequestException as exc:
        raise WeatherLocationError(f"Geocoding request failed for {location!r}: {exc}") from exc

    results = data.get("results") or []
    if not results:
        raise WeatherLocationError(f"Could not resolve location: {location!r}")

    top = results[0]
    return {
        "name": top.get("name"),
        "latitude": top.get("latitude"),
        "longitude": top.get("longitude"),
        "country": top.get("country"),
        "admin1": top.get("admin1"),
    }


def fetch_current_conditions(latitude: float, longitude: float) -> dict[str, Any]:
    """
    Current conditions for a coordinate pair.

    Returns: {"temperature_f": float, "humidity_pct": float,
              "wind_mph": float, "conditions": str}
    """
    resp = requests.get(
        _FORECAST_URL,
        params={
            "latitude": latitude,
            "longitude": longitude,
            "current": "temperature_2m,relative_humidity_2m,wind_speed_10m,weather_code",
            "temperature_unit": "fahrenheit",
            "wind_speed_unit": "mph",
            "timezone": "auto",
        },
        timeout=_TIMEOUT,
    )
    resp.raise_for_status()
    current = resp.json().get("current", {})
    return {
        "temperature_f": current.get("temperature_2m"),
        "humidity_pct": current.get("relative_humidity_2m"),
        "wind_mph": current.get("wind_speed_10m"),
        "conditions": _describe_code(current.get("weather_code")),
    }


def fetch_daily_forecast(latitude: float, longitude: float, days: int = 5) -> list[dict[str, Any]]:
    """
    Multi-day forecast for a coordinate pair.

    Returns a list of per-day dicts:
    [{"date": "2026-08-10", "high_f": float, "low_f": float,
      "precipitation_probability_pct": float, "conditions": str}, ...]
    """
    days = max(1, min(days, 16))
    resp = requests.get(
        _FORECAST_URL,
        params={
            "latitude": latitude,
            "longitude": longitude,
            "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code",
            "temperature_unit": "fahrenheit",
            "timezone": "auto",
            "forecast_days": days,
        },
        timeout=_TIMEOUT,
    )
    resp.raise_for_status()
    daily = resp.json().get("daily", {})

    dates = daily.get("time", [])
    highs = daily.get("temperature_2m_max", [])
    lows = daily.get("temperature_2m_min", [])
    precip = daily.get("precipitation_probability_max", [])
    codes = daily.get("weather_code", [])

    out = []
    for i, date in enumerate(dates):
        out.append(
            {
                "date": date,
                "high_f": highs[i] if i < len(highs) else None,
                "low_f": lows[i] if i < len(lows) else None,
                "precipitation_probability_pct": precip[i] if i < len(precip) else None,
                "conditions": _describe_code(codes[i] if i < len(codes) else None),
            }
        )
    return out
