# Massive + Lakebase Databricks App — with Weather Vector Search

Standalone extension of the Day 2 Massive + Lakebase Databricks App
boilerplate. Adds a second, independent unstructured-data pipeline:
harvest weather alerts/forecasts from the NWS API, embed them into Lakebase
(Postgres + pgvector), and expose semantic search over them.

**For the weather pipeline specifically — data source rationale, schema,
run instructions, limitations — see [README_WEATHER.md](./README_WEATHER.md).**

## Files

- `app.py` — Flask app. Base endpoints: `/healthz`, `/records`, `/sync`,
  `/watchlist`, `/news/sync`. Weather endpoints: `/weather/sync`,
  `/weather/search`.
- `lakebase.py` — Lakebase connection helper (`LAKEBASE_URL`, psycopg2 + SQLAlchemy).
- `massive_client.py` — Massive API client (base app, ticker data + news).
- `weather_client.py` — NWS API client (no auth needed): resolves locations
  to grid points, fetches active alerts + narrative forecasts.
- `setup_secrets.py` — one-time script to store the Massive API key +
  Lakebase URL in Databricks secret scopes.
- `notebooks/ingest_ticker_news_embeddings.py` — base app's news embeddings ETL (Spark).
- `notebooks/ingest_weather_embeddings.py` — weather embeddings ETL
  (plain Python/psycopg2, **not** Spark — see README_WEATHER.md for why).
- `sql/weather_schema.sql` — standalone DDL reference for the weather tables.
- `app.yaml` — Databricks App deployment config.
- `.env.example` — local dev env var template (copy to `.env`).

## Setup

1. Create a Lakebase instance with a native-password role (see the original
   Day 2 repo's README for the click-through steps — same process, not
   repeated here since it's unrelated to the weather work).
2. `cp .env.example .env` and fill in `LAKEBASE_URL` for local runs, or run
   `setup_secrets.py` from a Databricks notebook to store it as a secret for
   deployment.
3. `pip install -r requirements.txt`
4. `python app.py`
5. `curl http://localhost:8000/healthz` to confirm it's running.

Then follow the pipeline steps in [README_WEATHER.md](./README_WEATHER.md)
to sync, embed, and search weather data.

## Endpoints

- `GET /healthz` — health check
- `GET /records?limit=100` — read synced Massive records
- `POST /sync` — pull from Massive API into Lakebase
- `GET/POST /watchlist`, `DELETE /watchlist/<symbol>` — ticker watchlist
- `POST /news/sync` — pull ticker news into `ticker_news_documents`
- `POST /weather/sync` — harvest NWS alerts/forecasts into `weather_documents`
- `POST /weather/search` — semantic search over embedded weather documents
