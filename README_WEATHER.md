# Weather Intelligence — Unstructured Data → Lakebase Vector Search → REST API

Extends the Massive + Lakebase Databricks App boilerplate with a second,
independent RAG pipeline: harvest unstructured weather text, embed it into
Lakebase (Postgres + pgvector), and expose semantic search over it.

## Data source: National Weather Service API (api.weather.gov)

Chosen over OpenWeatherMap and NOAA's CPC discussion products because:

- No API key or account signup — one less credential to manage for a class
  assignment, and no risk of hitting a free-tier rate limit mid-demo.
- The `description` / `instruction` fields on active alerts and the
  `detailedForecast` field on forecast periods are genuinely free-text
  narrative (not just structured numbers with a label), which is what
  actually makes semantic search worth doing here — you can query "risk of
  flooding near rivers" and match text that never uses those exact words.
- Response shape is stable and well-documented, so the ETL logic isn't
  fighting an ambiguous/undocumented API contract.

Single-source only (no OpenWeatherMap mixed in), per the assignment's base
requirement.

## Schema decisions

**`weather_documents`** — one row per harvested item (alert or forecast
period). Mirrors `ticker_news_documents`'s role as the raw document store:

| column           | why |
|---|---|
| `id`              | Stable dedup key. NWS alert `id` field for alerts; a sha256 hash of `location + period number + startTime` for forecast periods, since NWS doesn't give forecast periods a stable id of their own. |
| `location`        | Input location string, kept as-is for filtering/display. |
| `source_type`     | `'alert'` or `'forecast'` — lets you filter retrieval by type later (see stretch goals). |
| `headline`        | Alert event name, or forecast period name (e.g. "Tonight"). |
| `narrative_text`  | The actual text that gets embedded. |
| `effective_at`    | Alert's effective/sent time, or forecast period's start time. |
| `payload`         | Raw API response, kept for provenance/debugging. |

**`weather_embeddings`** — one row per chunk (most documents = 1 chunk,
since NWS text is usually well under the chunk size):

| column | why |
|---|---|
| `document_id` | FK to `weather_documents.id`. |
| `chunk_index` | 0-based position within the document; `UNIQUE(document_id, chunk_index)` makes re-runs idempotent via `ON CONFLICT ... DO UPDATE`. |
| `chunk_text`  | The actual chunk that was embedded (returned by search so you can see what matched). |
| `embedding`   | `vector(384)`. |
| `model_name`  | Recorded per-row so you could mix models later without breaking anything. |

**Chunking:** `CHUNK_SIZE=800`, `CHUNK_OVERLAP=100` — same values as the
reference ticker-news pipeline, kept for consistency even though most NWS
narrative text (a few hundred characters) doesn't actually need chunking.
It mostly kicks in for alerts where `description` + `instruction` are
concatenated and can run long.

**Embedding model:** `sentence-transformers/all-MiniLM-L6-v2` (384-dim) —
same model as the existing ticker news pipeline, so both stay compatible
with the same `vector(384)` column type and `<=>` cosine-distance operator
conventions.

**Index:** HNSW (`vector_cosine_ops`) on `weather_embeddings.embedding` —
faster approximate search than IVFFlat at this small scale and doesn't
need a `lists` parameter tuned to table size up front.

## Running the pipeline end-to-end

1. **Deploy / run the app** (see main `README.md` for the full Databricks
   App setup — Lakebase instance, secrets, Git folder, etc.):
   ```
   python app.py
   ```

2. **Harvest** — sync alerts + forecasts for one or more locations:
   ```
   curl -X POST http://localhost:8000/weather/sync \
     -H "Content-Type: application/json" \
     -d '{"locations": ["Chicago, IL", "Austin, TX"], "limit": 50}'
   ```
   Locations can be `"City, ST"` (a small built-in lookup table in
   `weather_client.py` covers ~10 major cities — extend it, or pass
   `"lat,lon"` directly to bypass it entirely) or a raw `"lat,lon"` pair.

3. **Embed** — run the ingestion script (locally, or as a scheduled
   Databricks Workflow pointed at this file, same pattern as
   `notebooks/ingest_ticker_news_embeddings.py` but without needing a Spark
   cluster):
   ```
   python notebooks/ingest_weather_embeddings.py
   ```

4. **Search**:
   ```
   curl -X POST http://localhost:8000/weather/search \
     -H "Content-Type: application/json" \
     -d '{"query": "flash flood risk this weekend", "top_k": 5}'
   ```

## Known limitations / what I'd improve with more time

- **Geocoding is a hardcoded dict**, not a real geocoding API. Fine for a
  handful of demo cities, but doesn't scale — swapping in the free US
  Census Bureau geocoder (no key required) would remove this limitation
  entirely for US locations.
- **No scheduled re-sync yet** — `/weather/sync` is manually triggered.
  The stretch goal (a Databricks Workflow re-running it every N minutes)
  would keep alerts current automatically, which matters a lot for
  time-sensitive severe weather.
- **No `source_type` filter on `/weather/search` yet** — you can't yet ask
  "only search forecasts, not alerts." Straightforward to add as an
  optional `source_type` body param plus a `WHERE d.source_type = %s`
  clause.
- **No RAG summarization** — `/weather/search` returns raw ranked chunks,
  not an LLM-generated natural-language answer over them (the basic-RAG
  stretch goal).
- **HNSW benchmark not included** — didn't measure query latency with vs.
  without the index; at this data volume it's unlikely to matter, but at
  larger scale it would be worth confirming.
