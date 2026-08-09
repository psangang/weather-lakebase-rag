# Weather Forecast MCP Server + Agent

Day 3 homework: an MCP server exposing weather-forecast tools, wired to a
Databricks Agent Bricks agent that answers natural-language weather
questions and makes simple recommendations.

Branch: `weather-mcp-server-forecast-agent` (kept separate from the Day 2
weather-RAG code on `main`, no shared files).

> **Scope note:** this branch inherits the Day 2 weather-RAG files
> (`app.py`, `weather_client.py`, `massive_client.py`, `lakebase.py`,
> `templates/`, `README_WEATHER.md`) from `main` since it's a branch, not a
> fresh repo. Those files are unrelated to this submission. Everything for
> Day 3 lives in `mcp_server/`, `agent_system_prompt.md`, and this file.

## Architecture

```
User question ("Will it rain in Chicago tomorrow?")
        |
        v
Databricks Agent Bricks agent (system prompt in agent_system_prompt.md)
        |  calls tools over MCP (streamable-HTTP)
        v
mcp_server/weather_mcp_server.py  (MCPServer, @mcp.tool() functions)
        |  thin wrappers, no HTTP/parsing logic here
        v
mcp_server/weather_broker.py  (all HTTP calls + response parsing)
        |
        v
Open-Meteo API (geocoding + forecast, no key required)
```

## Weather API + auth

**Open-Meteo** (https://open-meteo.com) — chosen because it needs zero
signup and zero API key, so there's no secrets-management step for this
assignment. Used both endpoints:
- Geocoding API — resolves a free-text location string to lat/lon.
- Forecast API — current conditions + up to 16-day daily forecast.

## Tools exposed

All three live in `mcp_server/weather_mcp_server.py`:

1. **`get_current_weather(location)`** — temperature (°F), humidity,
   wind speed, and plain-English conditions for a location right now.

2. **`get_forecast(location, days=5)`** — a list of daily forecasts
   (high/low temp, precipitation probability, conditions) for the next
   1–16 days.

3. **`predict_umbrella_needed(location, date=None)`** — the "reasoning"
   tool. Pulls the forecast for the requested date and applies a simple
   threshold: recommends an umbrella if precipitation probability exceeds
   40% (see `UMBRELLA_RAIN_THRESHOLD_PCT` in the code). Returns the
   recommendation plus a one-line explanation of why, not just a raw
   number.

Every tool returns `{"error": "..."}` on a bad location or API failure
instead of raising — the MCP tool boundary catches everything, so a
malformed input never reaches the agent as a stack trace.

## Setup / run locally

```bash
cd mcp_server
pip install -r requirements.txt
python weather_mcp_server.py
```

Server starts on `http://0.0.0.0:8001` using the streamable-HTTP MCP
transport (port configurable via the `PORT` env var).

## Deploy as a Databricks App

1. Push this branch to GitHub.
2. In your Databricks workspace, create/update a Git folder pointing at the
   `weather-mcp-server-forecast-agent` branch.
3. Compute → Apps → Create App → point it at `mcp_server/` in that Git
   folder (uses `mcp_server/app.yaml`).
4. Deploy. Note the app URL — that's your MCP server endpoint.

**Deployed URL:** `https://weather-mcp-server-7474651253253817.aws.databricksapps.com/mcp`

## Register with Agent Bricks

1. In the Databricks workspace, go to the Agent Bricks / Agents section.
2. Register a new external MCP server, pointing at the deployed app URL
   from the step above.
3. Create a new agent, using the system prompt in
   [`agent_system_prompt.md`](./agent_system_prompt.md).
4. Confirm the agent lists all three tools once the MCP server is
   registered.

## Known limitations

- Open-Meteo's forecast horizon is 16 days — `predict_umbrella_needed`
  returns a clean error for dates beyond that rather than guessing.
- Geocoding picks the single top match for a location string (e.g.
  "Chicago, IL" not "Chicago, IL vs. Chicago, IN"). Ambiguous city names
  without a state may resolve to the most populous match.
- No severe weather alerts in this build (that's a stretch goal, not
  implemented) — this uses Open-Meteo only, not NWS.

## Demo: 3 example questions

Tested live in Agent Bricks against the deployed `weather-mcp-service`.

### 1. "Will it rain in Chicago tomorrow?"

Tool called: `get_forecast({"location": "Chicago, IL", "days": 2})`

```json
{
  "location": "Chicago",
  "forecast": [
    {"date": "2026-08-09", "high_f": 83.7, "low_f": 63.3, "precipitation_probability_pct": 32, "conditions": "overcast"},
    {"date": "2026-08-10", "high_f": 80.0, "low_f": 72.2, "precipitation_probability_pct": 43, "conditions": "moderate rain showers"}
  ]
}
```

**Agent's answer:** "Yes, rain is likely in Chicago tomorrow (August 10th). The forecast shows a 43% chance of precipitation with moderate rain showers expected, and temperatures ranging from 72°F to 80°F. You'll probably want to bring an umbrella!"

### 2. "Should I bring a jacket to Austin this weekend?"

Tool called: `get_forecast({"location": "Austin, TX", "days": 7})`

```json
{
  "location": "Austin",
  "forecast": [
    {"date": "2026-08-09", "high_f": 99.2, "low_f": 78.2, "precipitation_probability_pct": 14, "conditions": "overcast"},
    {"date": "2026-08-10", "high_f": 97.9, "low_f": 78.1, "precipitation_probability_pct": 5, "conditions": "overcast"},
    {"date": "2026-08-11", "high_f": 103.8, "low_f": 78.8, "precipitation_probability_pct": 1, "conditions": "overcast"},
    {"date": "2026-08-12", "high_f": 104.5, "low_f": 78.6, "precipitation_probability_pct": 0, "conditions": "partly cloudy"},
    {"date": "2026-08-13", "high_f": 104.7, "low_f": 77.2, "precipitation_probability_pct": 0, "conditions": "partly cloudy"},
    {"date": "2026-08-14", "high_f": 103.5, "low_f": 78.1, "precipitation_probability_pct": 1, "conditions": "overcast"},
    {"date": "2026-08-15", "high_f": 103.9, "low_f": 79.2, "precipitation_probability_pct": 2, "conditions": "overcast"}
  ]
}
```

**Agent's answer:** "You won't need a jacket in Austin this weekend. Temperatures will be very hot, with highs reaching 104-105°F and lows only dropping to the upper 70s (77-79°F). Even in the evenings it will stay quite warm, so lightweight, breathable clothing would be much more appropriate than a jacket!"

### 3. "What's the current temperature in Tokyo?"

Tool called: `get_current_weather({"location": "Tokyo"})`

```json
{
  "location": "Tokyo",
  "temperature_f": 73.0,
  "humidity_pct": 96,
  "wind_mph": 1.4,
  "conditions": "mainly clear"
}
```

**Agent's answer:** "The current temperature in Tokyo is 73°F with mainly clear skies. It's quite humid at 96% with very light winds around 1.4 mph."

### Observations

- The agent correctly chose `get_forecast` for the two future-looking questions
  and `get_current_weather` for the "right now" question — this matches
  system prompt rule #3, not a hardcoded routing decision.
- All three answers are grounded in the actual tool output (specific
  temperatures, percentages, and conditions), not generic weather
  small talk — confirms rule #1 (never state weather data from memory) held
  in practice.
