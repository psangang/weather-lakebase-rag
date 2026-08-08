"""
Client for the National Weather Service (NWS) API (api.weather.gov).

No API key required. Mirrors the shape of massive_client.py so the rest of
the app (sync endpoint, ingestion pipeline) follows the same conventions as
the ticker news pipeline, but this client is simpler: NWS has no auth and no
pagination, so there's no secret-scope lookup and no paginated_get generator.
"""

import hashlib
import os
import re
from datetime import datetime, timezone
from typing import Any

import requests

_BASE_URL = os.environ.get("NWS_API_BASE_URL", "https://api.weather.gov")
_DEFAULT_TIMEOUT = 30
_USER_AGENT = os.environ.get(
    "NWS_USER_AGENT", "weather-lakebase-homework (contact: student@example.com)"
)

# NWS requires a descriptive User-Agent identifying the app (not an API key,
# just good citizenship - they'll rate-limit or block generic/missing UAs).

# A small built-in city -> (lat, lon) lookup so the sync endpoint can accept
# "City, ST" strings without needing a separate geocoding API/key. Extend as
# needed, or bypass entirely by passing "lat,lon" directly as a location.
_CITY_COORDS: dict[str, tuple[float, float]] = {
    "chicago, il": (41.8781, -87.6298),
    "austin, tx": (30.2672, -97.7431),
    "new york, ny": (40.7128, -74.0060),
    "miami, fl": (25.7617, -80.1918),
    "los angeles, ca": (34.0522, -118.2437),
    "houston, tx": (29.7604, -95.3698),
    "seattle, wa": (47.6062, -122.3321),
    "denver, co": (39.7392, -104.9903),
    "atlanta, ga": (33.7490, -84.3880),
    "phoenix, az": (33.4484, -112.0740),
}

_LATLON_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")


class WeatherClient:
    """Thin wrapper around the NWS API: points -> alerts / forecast."""

    def __init__(self, base_url: str | None = None, timeout: int = _DEFAULT_TIMEOUT):
        self.base_url = (base_url or _BASE_URL).rstrip("/")
        self.timeout = timeout
        self._session = requests.Session()
        self._session.headers.update(
            {"User-Agent": _USER_AGENT, "Accept": "application/geo+json"}
        )

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        resp = self._session.get(f"{self.base_url}{path}", params=params, timeout=self.timeout)
        resp.raise_for_status()
        return resp.json()

    def resolve_location(self, location: str) -> tuple[float, float]:
        """Resolve a 'City, ST' string or 'lat,lon' string to (lat, lon)."""
        m = _LATLON_RE.match(location)
        if m:
            return float(m.group(1)), float(m.group(2))
        key = location.strip().lower()
        if key in _CITY_COORDS:
            return _CITY_COORDS[key]
        raise ValueError(
            f"Unknown location: {location!r}. Use 'lat,lon' or add it to "
            f"_CITY_COORDS in weather_client.py."
        )

    def get_grid_point(self, lat: float, lon: float) -> dict:
        """GET /points/{lat},{lon} -> office id + grid x/y + forecast URLs."""
        data = self.get(f"/points/{lat},{lon}")
        props = data.get("properties", {})
        return {
            "office": props.get("cwa"),
            "grid_x": props.get("gridX"),
            "grid_y": props.get("gridY"),
            "forecast_url": props.get("forecast"),
            "forecast_hourly_url": props.get("forecastHourly"),
        }

    def get_active_alerts(self, lat: float, lon: float) -> list[dict]:
        """GET /alerts/active?point={lat},{lon} -> alerts covering this point."""
        data = self.get("/alerts/active", params={"point": f"{lat},{lon}"})
        return data.get("features", [])

    def get_forecast(self, office: str, grid_x: int, grid_y: int) -> list[dict]:
        """GET /gridpoints/{office}/{x},{y}/forecast -> narrative forecast periods."""
        data = self.get(f"/gridpoints/{office}/{grid_x},{grid_y}/forecast")
        return data.get("properties", {}).get("periods", [])

    def fetch_for_location(self, location: str) -> list[dict]:
        """
        Full harvest for one location string: resolve -> grid point -> alerts
        + forecast, normalized into document dicts ready for weather_documents.
        """
        lat, lon = self.resolve_location(location)
        grid = self.get_grid_point(lat, lon)

        docs: list[dict] = []

        for alert in self.get_active_alerts(lat, lon):
            docs.append(_normalize_alert(location, alert))

        if grid["office"] and grid["grid_x"] is not None and grid["grid_y"] is not None:
            periods = self.get_forecast(grid["office"], grid["grid_x"], grid["grid_y"])
            for period in periods:
                docs.append(_normalize_forecast_period(location, period))

        return docs


def _normalize_alert(location: str, alert: dict) -> dict:
    """Turn one NWS alert GeoJSON feature into a weather_documents row dict."""
    props = alert.get("properties", {})
    description = (props.get("description") or "").strip()
    instruction = (props.get("instruction") or "").strip()
    narrative = "\n\n".join(p for p in (description, instruction) if p)
    return {
        "id": props.get("id") or alert.get("id"),
        "location": location,
        "source_type": "alert",
        "headline": props.get("event") or props.get("headline") or "Weather Alert",
        "narrative_text": narrative,
        "effective_at": props.get("effective") or props.get("sent"),
        "payload": alert,
        "synced_at": datetime.now(timezone.utc).isoformat(),
    }


def _normalize_forecast_period(location: str, period: dict) -> dict:
    """Turn one NWS forecast period into a weather_documents row dict."""
    stable_key = f"{location}|forecast|{period.get('number')}|{period.get('startTime')}"
    doc_id = hashlib.sha256(stable_key.encode("utf-8")).hexdigest()[:32]
    return {
        "id": doc_id,
        "location": location,
        "source_type": "forecast",
        "headline": period.get("name", "Forecast"),
        "narrative_text": (period.get("detailedForecast") or "").strip(),
        "effective_at": period.get("startTime"),
        "payload": period,
        "synced_at": datetime.now(timezone.utc).isoformat(),
    }
