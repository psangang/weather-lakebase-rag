"""
Weather MCP server.

Exposes weather-forecast tools over the Model Context Protocol using
streamable-HTTP transport, same pattern as mcp_server/alpaca_mcp_server.py
in the Day 3 reference repo. Every tool function here is a thin wrapper:
all HTTP calls / response parsing live in weather_broker.py, not here.

Run locally:
    python weather_mcp_server.py

Deploy as a Databricks App using app.yaml (same folder).
"""

from __future__ import annotations

import logging
import os
from datetime import date as date_cls
from datetime import datetime

from mcp.server import MCPServer

import weather_broker
from weather_broker import WeatherLocationError

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("weather-mcp-server")

mcp = MCPServer("weather-forecast-mcp")

# Threshold used by predict_umbrella_needed(). Kept as a named constant, not
# a magic number, so the "reasoning" behind the recommendation is visible
# and easy to point to when explaining the tool.
UMBRELLA_RAIN_THRESHOLD_PCT = 40


def _resolve(location: str) -> dict:
    """Shared geocode step used by every tool below. Raises WeatherLocationError
    on an unresolvable location - callers catch this and return a clean
    error dict instead of letting a stack trace reach the agent."""
    return weather_broker.geocode_location(location)


@mcp.tool()
def get_current_weather(location: str) -> dict:
    """
    Get current weather conditions for a location.

    Args:
        location: A place name, e.g. "Chicago, IL", "Austin", "Tokyo", or a
            zip code. Free text - resolved via geocoding.

    Returns:
        On success: {"location": str, "temperature_f": float,
                      "humidity_pct": float, "wind_mph": float,
                      "conditions": str}
        On failure: {"error": str} - the location could not be resolved or
                      the weather API call failed. Never raises.
    """
    try:
        place = _resolve(location)
        conditions = weather_broker.fetch_current_conditions(
            place["latitude"], place["longitude"]
        )
        return {"location": place["name"], **conditions}
    except WeatherLocationError as exc:
        return {"error": str(exc)}
    except Exception as exc:  # noqa: BLE001 - tool boundary: never raise, always return a clean error
        logger.exception("get_current_weather failed")
        return {"error": f"Weather lookup failed: {exc}"}


@mcp.tool()
def get_forecast(location: str, days: int = 5) -> dict:
    """
    Get a multi-day weather forecast for a location.

    Args:
        location: A place name or zip code, resolved via geocoding.
        days: Number of days to forecast, 1-16. Defaults to 5.

    Returns:
        On success: {"location": str, "forecast": [
            {"date": str, "high_f": float, "low_f": float,
             "precipitation_probability_pct": float, "conditions": str}, ...
        ]}
        On failure: {"error": str}. Never raises.
    """
    try:
        place = _resolve(location)
        forecast = weather_broker.fetch_daily_forecast(
            place["latitude"], place["longitude"], days=days
        )
        return {"location": place["name"], "forecast": forecast}
    except WeatherLocationError as exc:
        return {"error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        logger.exception("get_forecast failed")
        return {"error": f"Forecast lookup failed: {exc}"}


@mcp.tool()
def predict_umbrella_needed(location: str, date: str | None = None) -> dict:
    """
    Recommend whether to bring an umbrella for a location on a given date.

    This is a derived judgment call, not a raw API passthrough: it pulls the
    forecast for the requested date and applies a simple threshold rule -
    recommend an umbrella if precipitation probability exceeds
    UMBRELLA_RAIN_THRESHOLD_PCT (40%). The reasoning is returned alongside
    the recommendation so the agent (and the end user) can see why.

    Args:
        location: A place name or zip code, resolved via geocoding.
        date: ISO date string "YYYY-MM-DD" to check. Defaults to today if
            omitted. Must fall within the next 16 days (Open-Meteo's
            forecast horizon) - dates further out return an error rather
            than a guess.

    Returns:
        On success: {"location": str, "date": str, "umbrella_recommended": bool,
                      "precipitation_probability_pct": float, "conditions": str,
                      "reasoning": str}
        On failure: {"error": str}. Never raises, never guesses beyond the
                      forecast data actually returned by the API.
    """
    try:
        place = _resolve(location)
    except WeatherLocationError as exc:
        return {"error": str(exc)}

    target_date = date or date_cls.today().isoformat()
    try:
        datetime.strptime(target_date, "%Y-%m-%d")
    except ValueError:
        return {"error": f"Invalid date format: {target_date!r}. Use YYYY-MM-DD."}

    try:
        forecast = weather_broker.fetch_daily_forecast(
            place["latitude"], place["longitude"], days=16
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("predict_umbrella_needed forecast fetch failed")
        return {"error": f"Forecast lookup failed: {exc}"}

    day = next((d for d in forecast if d["date"] == target_date), None)
    if day is None:
        return {
            "error": (
                f"No forecast available for {target_date} in {place['name']!r}. "
                "Open-Meteo only forecasts up to 16 days out."
            )
        }

    precip_pct = day["precipitation_probability_pct"] or 0
    needs_umbrella = precip_pct > UMBRELLA_RAIN_THRESHOLD_PCT

    return {
        "location": place["name"],
        "date": target_date,
        "umbrella_recommended": needs_umbrella,
        "precipitation_probability_pct": precip_pct,
        "conditions": day["conditions"],
        "reasoning": (
            f"Precipitation probability is {precip_pct}%, which "
            f"{'exceeds' if needs_umbrella else 'is below'} the "
            f"{UMBRELLA_RAIN_THRESHOLD_PCT}% threshold used for this "
            f"recommendation."
        ),
    }


if __name__ == "__main__":
    port = int(os.getenv("PORT", 8001))
    logger.info("Starting weather MCP server on port %s (streamable-http)", port)
    mcp.settings.port = port
    mcp.settings.host = "0.0.0.0"
    mcp.run(transport="streamable-http")