"""
Databricks App:
- Serves a small Flask API
- Reads/writes to Lakebase (Databricks-managed Postgres) via lakebase.py
- Pulls data from the Massive API via massive_client.py and syncs it into Lakebase
- Pulls unstructured weather text from the NWS API via weather_client.py,
  embeds it, and exposes a semantic search endpoint over it (weather homework)

Run locally:
    python app.py

Deploy as a Databricks App using app.yaml.
"""

import json as _json
import logging
import os
import re

import requests
from databricks.sdk import WorkspaceClient
from flask import Flask, jsonify, render_template, request
from sentence_transformers import SentenceTransformer

import lakebase
from databricks.sdk.service.serving import ChatMessage, ChatMessageRole
from massive_client import MassiveClient
from weather_client import WeatherClient

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("massive-app")

app = Flask(__name__)
_w = WorkspaceClient()

TABLE_NAME = os.environ.get("MASSIVE_TABLE_NAME", "massive_records")
WATCHLIST_TABLE_NAME = os.environ.get("WATCHLIST_TABLE_NAME", "watchlist")
NEWS_TABLE_NAME = os.environ.get("NEWS_TABLE_NAME", "ticker_news_documents")

WEATHER_DOCS_TABLE = os.environ.get("WEATHER_DOCS_TABLE", "weather_documents")
WEATHER_EMBEDDINGS_TABLE = os.environ.get("WEATHER_EMBEDDINGS_TABLE", "weather_embeddings")
DEFAULT_WEATHER_LOCATIONS = [
    loc.strip()
    for loc in os.environ.get("WEATHER_LOCATIONS", "Chicago, IL,Austin, TX").split(",")
    if loc.strip()
]

# Loaded ONCE at module/app startup, not per-request - this model load is the
# expensive part (a few hundred ms to a couple seconds), so paying that cost
# on every /weather/search call would make the endpoint unusably slow.
EMBEDDING_MODEL_NAME = os.environ.get("EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2")
_embedding_model = SentenceTransformer(EMBEDDING_MODEL_NAME)

# Databricks Foundation Model Serving endpoint used for the optional RAG
# summary in GET /weather/search. Change via env var if your workspace uses
# a different pay-per-token endpoint name (Compute > Serving in the UI).
LLM_SERVING_ENDPOINT = os.environ.get("LLM_SERVING_ENDPOINT", "databricks-meta-llama-3-3-70b-instruct")

# Tickers to fetch news for by default (comma-separated), e.g. "AAPL,MSFT,GOOGL"
DEFAULT_NEWS_TICKERS = [
    t.strip().upper()
    for t in os.environ.get("NEWS_TICKERS", "AAPL,MSFT,GOOGL,AMZN,TSLA").split(",")
    if t.strip()
]

# Basic stock ticker shape check: 1-10 uppercase letters, with an optional
# ".X" or ".XX" share-class suffix (e.g. "BRK.B"). This rejects obviously
# malformed input before we even call the Massive API.
_TICKER_RE = re.compile(r"^[A-Z]{1,10}(\.[A-Z]{1,2})?$")


def ensure_table():
    """Create the destination table in Lakebase if it doesn't exist yet."""
    lakebase.run_write(
        f"""
        CREATE TABLE IF NOT EXISTS {TABLE_NAME} (
            id TEXT PRIMARY KEY,
            payload JSONB NOT NULL,
            synced_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )


def ensure_watchlist_table():
    """Create the watchlist table in Lakebase if it doesn't exist yet."""
    lakebase.run_write(
        f"""
        CREATE TABLE IF NOT EXISTS {WATCHLIST_TABLE_NAME} (
            symbol TEXT NOT NULL,
            email TEXT NOT NULL,
            latest_price NUMERIC,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (symbol, email)
        )
        """
    )


def ensure_news_table():
    """
    Create the raw ticker-news documents table in Lakebase if it doesn't
    exist yet. This is the RAW document store the embeddings notebook reads
    from to compute vector embeddings into a separate embeddings table.
    """
    lakebase.run_write(
        f"""
        CREATE TABLE IF NOT EXISTS {NEWS_TABLE_NAME} (
            id TEXT PRIMARY KEY,
            ticker TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT,
            author TEXT,
            article_url TEXT,
            publisher_name TEXT,
            keywords JSONB,
            sentiment TEXT,
            sentiment_reasoning TEXT,
            published_utc TIMESTAMPTZ,
            payload JSONB NOT NULL,
            synced_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    lakebase.run_write(
        f"CREATE INDEX IF NOT EXISTS idx_{NEWS_TABLE_NAME}_ticker "
        f"ON {NEWS_TABLE_NAME} (ticker)"
    )


def ensure_weather_tables():
    """
    Create weather_documents (raw harvested alerts/forecasts) and
    weather_embeddings (pgvector rows produced by
    notebooks/ingest_weather_embeddings.py) if they don't exist yet.

    Mirrors ensure_news_table()'s role for the ticker news pipeline, but for
    the weather homework. weather_embeddings.embedding is a single
    384-dim vector column (matching sentence-transformers/all-MiniLM-L6-v2),
    so it stays queryable with the same pgvector <=> operator conventions
    used elsewhere in this app.
    """
    lakebase.run_write("CREATE EXTENSION IF NOT EXISTS vector")

    lakebase.run_write(
        f"""
        CREATE TABLE IF NOT EXISTS {WEATHER_DOCS_TABLE} (
            id TEXT PRIMARY KEY,
            location TEXT NOT NULL,
            source_type TEXT NOT NULL,
            headline TEXT,
            narrative_text TEXT NOT NULL,
            effective_at TIMESTAMPTZ,
            payload JSONB NOT NULL,
            synced_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    lakebase.run_write(
        f"CREATE INDEX IF NOT EXISTS idx_{WEATHER_DOCS_TABLE}_location "
        f"ON {WEATHER_DOCS_TABLE} (location)"
    )

    lakebase.run_write(
        f"""
        CREATE TABLE IF NOT EXISTS {WEATHER_EMBEDDINGS_TABLE} (
            id BIGSERIAL PRIMARY KEY,
            document_id TEXT NOT NULL REFERENCES {WEATHER_DOCS_TABLE}(id),
            chunk_index INT NOT NULL DEFAULT 0,
            chunk_text TEXT NOT NULL,
            embedding vector(384) NOT NULL,
            model_name TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (document_id, chunk_index)
        )
        """
    )
    # HNSW index for fast approximate cosine-similarity search. Safe to run
    # every request - CREATE INDEX IF NOT EXISTS is a no-op once it exists.
    lakebase.run_write(
        f"""
        CREATE INDEX IF NOT EXISTS idx_{WEATHER_EMBEDDINGS_TABLE}_hnsw
        ON {WEATHER_EMBEDDINGS_TABLE}
        USING hnsw (embedding vector_cosine_ops)
        """
    )


def _current_user_email() -> str:
    """
    Resolve the current user's email so the watchlist can be personalized.
    Databricks Apps inject the logged-in user's identity via the
    X-Forwarded-Email header on every request. Fall back to the Databricks
    SDK's current_user API for local development where that header isn't set.
    """
    header_email = request.headers.get("X-Forwarded-Email")
    if header_email:
        return header_email
    return _w.current_user.me().user_name


@app.route("/healthz")
def healthz():
    return jsonify({"status": "ok"})


@app.errorhandler(Exception)
def handle_exception(err):
    """Ensure all unhandled errors return JSON (not an HTML error page),
    so the frontend's resp.json() call never chokes on HTML."""
    logger.exception("Unhandled exception while processing request")
    status_code = getattr(err, "code", 500)
    if not isinstance(status_code, int):
        status_code = 500
    return jsonify({"error": str(err)}), status_code


@app.route("/")
def index():
    """Simple UI to submit a list of stock symbols to sync from Massive."""
    return render_template("index.html")


@app.route("/records")
def list_records():
    """Read records already synced into Lakebase."""
    limit = int(request.args.get("limit", 100))
    rows = lakebase.run_query(
        f"SELECT id, payload, synced_at FROM {TABLE_NAME} ORDER BY synced_at DESC LIMIT %s",
        (limit,),
    )
    return jsonify(rows)


@app.route("/sync", methods=["POST"])
def sync_from_massive():
    """
    Pull data from the Massive API (paginated, potentially huge dataset) and
    upsert it into Lakebase in batches.
    """
    ensure_table()
    client = MassiveClient()
    path = request.json.get("path", "/records") if request.is_json else "/records"
    batch_size = int(request.args.get("batch_size", 500))

    batch = []
    total = 0
    for item in client.paginated_get(path):
        batch.append(item)
        if len(batch) >= batch_size:
            total += _upsert_batch(batch)
            batch = []
    if batch:
        total += _upsert_batch(batch)

    return jsonify({"synced": total})


@app.route("/news/sync", methods=["POST"])
def sync_news_from_massive():
    """
    Pull recent news articles for a set of tickers from Massive (ONE API
    call per ticker, via MassiveClient.get_news) and upsert them into the
    ticker_news_documents table in Lakebase.

    Body (optional JSON): {"tickers": ["AAPL", "MSFT"], "limit": 50}
    Defaults to DEFAULT_NEWS_TICKERS when no tickers are supplied.
    """
    ensure_news_table()
    client = MassiveClient()
    body = request.json if request.is_json else {}
    tickers = body.get("tickers") or DEFAULT_NEWS_TICKERS
    tickers = [t.strip().upper() for t in tickers if isinstance(t, str) and t.strip()]
    limit = int(body.get("limit", 50))

    total = 0
    for ticker in tickers:
        if not _TICKER_RE.match(ticker):
            continue
        articles = client.get_news(ticker, limit=limit)
        total += _upsert_news_batch(ticker, articles)

    return jsonify({"synced": total, "tickers": tickers})


@app.route("/watchlist", methods=["GET"])
def get_watchlist():
    """Return the current user's watchlist symbols, with their last known price."""
    ensure_watchlist_table()
    email = _current_user_email()
    rows = lakebase.run_query(
        f"SELECT symbol, email, latest_price, updated_at FROM {WATCHLIST_TABLE_NAME} "
        f"WHERE email = %s ORDER BY symbol ASC",
        (email,),
    )
    return jsonify(rows)


@app.route("/watchlist", methods=["POST"])
def add_to_watchlist():
    """
    Fetch the latest price for a single stock symbol from Massive using
    exactly ONE API call (see MassiveClient.get_latest_price), then add/
    update that symbol on the watchlist in Lakebase.
    """
    ensure_watchlist_table()
    if request.is_json:
        symbol = request.json.get("symbol", "")
    else:
        symbol = request.form.get("symbol", "")
    symbol = symbol.strip().upper() if isinstance(symbol, str) else ""

    if not symbol or not _TICKER_RE.match(symbol):
        return jsonify({"error": f"Invalid ticker symbol: {symbol!r}"}), 400

    client = MassiveClient()
    try:
        data = client.get_latest_price(symbol)  # <-- single API call, latest price only
    except requests.HTTPError:
        return jsonify({"error": f"Unknown ticker symbol: {symbol}"}), 400

    price = _extract_latest_price(data)
    if price is None:
        return jsonify({"error": f"No price data available for ticker: {symbol}"}), 400

    email = _current_user_email()
    lakebase.run_write(
        f"""
        INSERT INTO {WATCHLIST_TABLE_NAME} (symbol, email, latest_price, updated_at)
        VALUES (%s, %s, %s, now())
        ON CONFLICT (symbol, email) DO UPDATE
        SET latest_price = EXCLUDED.latest_price,
            updated_at = EXCLUDED.updated_at
        """,
        (symbol, email, price),
    )
    return jsonify({"symbol": symbol, "email": email, "latest_price": price})


@app.route("/watchlist/<symbol>", methods=["DELETE"])
def delete_from_watchlist(symbol: str):
    """Remove a single symbol from the current user's watchlist."""
    ensure_watchlist_table()
    symbol = symbol.strip().upper() if isinstance(symbol, str) else ""
    if not symbol or not _TICKER_RE.match(symbol):
        return jsonify({"error": f"Invalid ticker symbol: {symbol!r}"}), 400

    email = _current_user_email()
    deleted = lakebase.run_write(
        f"DELETE FROM {WATCHLIST_TABLE_NAME} WHERE symbol = %s AND email = %s",
        (symbol, email),
    )
    if not deleted:
        return jsonify({"error": f"{symbol} is not on your watchlist"}), 404
    return jsonify({"symbol": symbol, "email": email, "deleted": True})


# ---------------------------------------------------------------------------
# Weather homework: harvest (sync) + retrieve (search)
# ---------------------------------------------------------------------------


@app.route("/weather/sync", methods=["POST"])
def sync_weather():
    """
    Pull active alerts + narrative forecasts for a set of locations from the
    NWS API (via WeatherClient) and upsert them into weather_documents.

    Body (optional JSON): {"locations": ["Chicago, IL", "Austin, TX"], "limit": 50}
    "limit" caps how many documents are upserted per location (alerts are
    usually few; forecast periods are capped at 50 by default from NWS anyway).
    Defaults to DEFAULT_WEATHER_LOCATIONS when no locations are supplied.
    """
    ensure_weather_tables()
    client = WeatherClient()
    body = request.json if request.is_json else {}
    locations = body.get("locations") or DEFAULT_WEATHER_LOCATIONS
    locations = [loc.strip() for loc in locations if isinstance(loc, str) and loc.strip()]
    limit = int(body.get("limit", 50))

    total = 0
    synced_locations = []
    for location in locations:
        try:
            docs = client.fetch_for_location(location)
        except (requests.HTTPError, ValueError) as exc:
            logger.warning("Skipping location %r: %s", location, exc)
            continue
        total += _upsert_weather_batch(docs[:limit])
        synced_locations.append(location)

    return jsonify({"synced": total, "locations": synced_locations})


def _run_weather_search(query: str, top_k: int = 5, source_type: str | None = None) -> list[dict]:
    """
    Core retrieval step: embed the query, find the top_k nearest chunks in
    weather_embeddings via pgvector cosine distance, optionally restricted
    to one source_type ("alert" or "forecast"). Shared by both the POST and
    GET /weather/search routes so the SQL lives in exactly one place.
    """
    count = lakebase.run_query(f"SELECT count(*) AS n FROM {WEATHER_EMBEDDINGS_TABLE}")
    if not count or count[0]["n"] == 0:
        return []

    query_embedding = _embedding_model.encode(query).tolist()
    embedding_literal = "[" + ",".join(repr(float(x)) for x in query_embedding) + "]"

    where_clause = "WHERE d.source_type = %s" if source_type else ""
    params = [embedding_literal]
    if source_type:
        params.append(source_type)
    params.append(embedding_literal)
    params.append(top_k)

    return lakebase.run_query(
        f"""
        SELECT d.id AS document_id, d.location, d.source_type, d.headline,
               d.narrative_text, e.chunk_text,
               1 - (e.embedding <=> %s::vector) AS similarity
        FROM {WEATHER_EMBEDDINGS_TABLE} e
        JOIN {WEATHER_DOCS_TABLE} d ON d.id = e.document_id
        {where_clause}
        ORDER BY e.embedding <=> %s::vector
        LIMIT %s
        """,
        tuple(params),
    )


def _summarize_weather_results(query: str, results: list[dict]) -> str:
    """
    Basic RAG step: hand the top retrieved chunks to a Databricks-hosted LLM
    and ask for a short natural-language answer grounded only in that text.
    Uses the pay-per-token Foundation Model Serving endpoint already
    reachable via the same WorkspaceClient used elsewhere in this app - no
    separate API key needed.
    """
    if not results:
        return "No matching weather documents were found for this query."

    context = "\n\n".join(
        f"[{r['location']} - {r['source_type']}] {r['chunk_text']}" for r in results
    )
    prompt = (
        "You are a weather assistant. Answer the user's question in 2-4 "
        "sentences, using ONLY the weather excerpts below. If the excerpts "
        "don't answer the question, say so plainly instead of guessing.\n\n"
        f"Question: {query}\n\nExcerpts:\n{context}"
    )

    try:
        response = _w.serving_endpoints.query(
            name=LLM_SERVING_ENDPOINT,
            messages=[ChatMessage(role=ChatMessageRole.USER, content=prompt)],
            max_tokens=200,
        )
        return response.choices[0].message.content.strip()
    except Exception as exc:  # noqa: BLE001 - summary is best-effort, never fatal
        logger.warning("LLM summary failed: %s", exc)
        return "(Summary unavailable: " + str(exc) + ")"


@app.route("/weather/search", methods=["POST"])
def search_weather():
    """
    Semantic search over weather_embeddings using pgvector cosine distance.

    Body: {"query": "flash flood risk this weekend", "top_k": 5,
           "source_type": "alert"}  (source_type optional)
    Returns the top_k most similar chunks, each with location, headline,
    narrative text, the matched chunk, and a similarity score in [0, 1].
    """
    ensure_weather_tables()
    body = request.json if request.is_json else {}

    query = (body.get("query") or "").strip()
    if not query:
        return jsonify({"error": "Missing required field: query"}), 400

    try:
        top_k = int(body.get("top_k", 5))
    except (TypeError, ValueError):
        top_k = 5
    top_k = max(1, min(top_k, 20))  # clamp to [1, 20] per the spec

    # Optional filter: restrict retrieval to one source (e.g. "alert" or
    # "forecast"), so a query can ask "just show me active warnings" vs.
    # "just show me the forecast discussion" instead of mixing both.
    source_type = (body.get("source_type") or "").strip() or None

    results = _run_weather_search(query, top_k=top_k, source_type=source_type)
    return jsonify({"query": query, "source_type": source_type, "results": results})


@app.route("/weather/search", methods=["GET"])
def search_weather_get():
    """
    GET variant of semantic search, with an optional RAG summary.

    Query params: ?query=flash+flood+risk&top_k=5&source_type=alert&summary=true
    Same retrieval as the POST route. When summary=true, also calls an LLM
    to write a short natural-language answer grounded in the retrieved
    chunks (basic RAG) - this is the stretch-goal addition.
    """
    ensure_weather_tables()

    query = (request.args.get("query") or "").strip()
    if not query:
        return jsonify({"error": "Missing required query param: query"}), 400

    try:
        top_k = int(request.args.get("top_k", 5))
    except (TypeError, ValueError):
        top_k = 5
    top_k = max(1, min(top_k, 20))

    source_type = (request.args.get("source_type") or "").strip() or None
    want_summary = request.args.get("summary", "").lower() in ("1", "true", "yes")

    results = _run_weather_search(query, top_k=top_k, source_type=source_type)

    payload = {"query": query, "source_type": source_type, "results": results}
    if want_summary:
        payload["summary"] = _summarize_weather_results(query, results)
    return jsonify(payload)


def _upsert_weather_batch(docs: list[dict]) -> int:
    """Upsert a batch of normalized weather documents into weather_documents."""
    count = 0
    with lakebase.get_connection() as conn:
        with conn.cursor() as cur:
            for doc in docs:
                cur.execute(
                    f"""
                    INSERT INTO {WEATHER_DOCS_TABLE} (
                        id, location, source_type, headline, narrative_text,
                        effective_at, payload, synced_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, now())
                    ON CONFLICT (id) DO UPDATE
                    SET location = EXCLUDED.location,
                        source_type = EXCLUDED.source_type,
                        headline = EXCLUDED.headline,
                        narrative_text = EXCLUDED.narrative_text,
                        effective_at = EXCLUDED.effective_at,
                        payload = EXCLUDED.payload,
                        synced_at = EXCLUDED.synced_at
                    """,
                    (
                        doc["id"],
                        doc["location"],
                        doc["source_type"],
                        doc.get("headline"),
                        doc["narrative_text"],
                        doc.get("effective_at"),
                        _json.dumps(doc["payload"]),
                    ),
                )
                count += 1
        conn.commit()
    return count


def _extract_latest_price(data: dict) -> float | None:
    """Pull the trade price out of the Massive 'previous close' response shape.

    The /v2/aggs/ticker/{symbol}/prev endpoint returns "results" as a LIST
    containing a single aggregate bar (not a dict).
    """
    if not isinstance(data, dict):
        return None
    if data.get("status") not in (None, "OK") or data.get("resultsCount") == 0:
        return None
    results = data.get("results", data)
    if isinstance(results, list):
        results = results[0] if results else None
    if isinstance(results, dict):
        for key in ("c", "p", "price", "last_price", "vw"):
            if key in results:
                return results[key]
    return None


def _upsert_batch(items: list[dict]) -> int:
    """Upsert a batch of Massive API items into Lakebase, one statement per row."""
    count = 0
    with lakebase.get_connection() as conn:
        with conn.cursor() as cur:
            for item in items:
                cur.execute(
                    f"""
                    INSERT INTO {TABLE_NAME} (id, payload, synced_at)
                    VALUES (%s, %s, now())
                    ON CONFLICT (id) DO UPDATE
                    SET payload = EXCLUDED.payload,
                        synced_at = EXCLUDED.synced_at
                    """,
                    (str(item.get("id")), _json.dumps(item)),
                )
                count += 1
            conn.commit()
    return count


def _upsert_news_batch(ticker: str, articles: list[dict]) -> int:
    """Upsert news articles for a single ticker into the news documents table."""
    count = 0
    with lakebase.get_connection() as conn:
        with conn.cursor() as cur:
            for article in articles:
                sentiment = None
                sentiment_reasoning = None
                for insight in article.get("insights", []) or []:
                    if insight.get("ticker") == ticker:
                        sentiment = insight.get("sentiment")
                        sentiment_reasoning = insight.get("sentiment_reasoning")
                        break

                publisher = article.get("publisher") or {}
                cur.execute(
                    f"""
                    INSERT INTO {NEWS_TABLE_NAME} (
                        id, ticker, title, description, author, article_url,
                        publisher_name, keywords, sentiment, sentiment_reasoning,
                        published_utc, payload, synced_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
                    ON CONFLICT (id) DO UPDATE
                    SET ticker = EXCLUDED.ticker,
                        title = EXCLUDED.title,
                        description = EXCLUDED.description,
                        author = EXCLUDED.author,
                        article_url = EXCLUDED.article_url,
                        publisher_name = EXCLUDED.publisher_name,
                        keywords = EXCLUDED.keywords,
                        sentiment = EXCLUDED.sentiment,
                        sentiment_reasoning = EXCLUDED.sentiment_reasoning,
                        published_utc = EXCLUDED.published_utc,
                        payload = EXCLUDED.payload,
                        synced_at = EXCLUDED.synced_at
                    """,
                    (
                        str(article.get("id")),
                        ticker,
                        article.get("title", ""),
                        article.get("description"),
                        article.get("author"),
                        article.get("article_url"),
                        publisher.get("name"),
                        _json.dumps(article.get("keywords", [])),
                        sentiment,
                        sentiment_reasoning,
                        article.get("published_utc"),
                        _json.dumps(article),
                    ),
                )
                count += 1
            conn.commit()
    return count


if __name__ == "__main__":
    host = os.getenv("FLASK_RUN_HOST", "0.0.0.0")
    port = int(os.getenv("FLASK_RUN_PORT", 8000))
    print(f"Flask app running on http://{host}:{port}")
    app.run(debug=True, host=host, port=port)
