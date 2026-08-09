# Day 3 Submission — Weather Forecast MCP Server + Agent

## Repo & branch

- **Repo:** https://github.com/psangang/weather-lakebase-rag
- **Branch:** `weather-mcp-server-forecast-agent`
- **Direct link to Day 3 files:** https://github.com/psangang/weather-lakebase-rag/tree/weather-mcp-server-forecast-agent/mcp_server

> Note: this branch was created off `main` (which holds Day 2's weather-RAG
> submission), so it inherits those files rather than starting from a clean
> repo. Day 2 and Day 3 are kept on separate branches of the same repo so
> nothing gets duplicated or lost across days. Everything relevant to this
> submission lives in `mcp_server/`, `agent_system_prompt.md`, and
> `README_MCP_AGENT.md` at the repo root on this branch — Day 2's files
> (`app.py`, `weather_client.py`, etc.) are unrelated to this submission.

## Live deployment

- **MCP server (Databricks App):**
  `https://weather-mcp-server-7474651253253817.aws.databricksapps.com/mcp`
- **Registered as:** `main.default.weather-mcp-service` (Unity Catalog MCP
  Service, via AI Gateway)
- **Agent:** Supervisor Agent in Agent Bricks, using the above MCP service
  as its tool source, with the system prompt in `agent_system_prompt.md`

## What's included

| Requirement | Where |
|---|---|
| MCP server (3 tools, thin wrappers) | `mcp_server/weather_mcp_server.py` |
| Adapter module (all HTTP/parsing) | `mcp_server/weather_broker.py` |
| `requirements.txt` / `app.yaml` | `mcp_server/` |
| Agent system prompt | `agent_system_prompt.md` |
| Full README (architecture, setup, demo) | `README_MCP_AGENT.md` |
| 3 demo questions + tool calls + answers | `README_MCP_AGENT.md`, "Demo" section |
| Error-handling demo (bad location) | `README_MCP_AGENT.md`, "Demo" section, #4 |

## Weather API used

Open-Meteo (https://open-meteo.com) — no API key, no signup required, so
no Databricks secret was needed for this submission.

## Quick summary of the three tools

1. `get_current_weather(location)` — current conditions
2. `get_forecast(location, days)` — up to 16-day forecast
3. `predict_umbrella_needed(location, date)` — threshold-based
   recommendation (rain > 40%) with stated reasoning, not a raw passthrough

Full details, architecture diagram, setup steps, and all demo transcripts
are in `README_MCP_AGENT.md` on the branch linked above.
