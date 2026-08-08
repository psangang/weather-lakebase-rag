-- Weather homework schema. Also created automatically by
-- app.ensure_weather_tables() on first request, but kept here as a
-- standalone reference you can run directly in a Databricks SQL editor /
-- psql session against your Lakebase instance.

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS weather_documents (
    id             TEXT PRIMARY KEY,
    location       TEXT NOT NULL,
    source_type    TEXT NOT NULL,          -- 'alert' | 'forecast'
    headline       TEXT,
    narrative_text TEXT NOT NULL,
    effective_at   TIMESTAMPTZ,
    payload        JSONB NOT NULL,
    synced_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_weather_documents_location
    ON weather_documents (location);

CREATE TABLE IF NOT EXISTS weather_embeddings (
    id            BIGSERIAL PRIMARY KEY,
    document_id   TEXT NOT NULL REFERENCES weather_documents(id),
    chunk_index   INT NOT NULL DEFAULT 0,
    chunk_text    TEXT NOT NULL,
    embedding     vector(384) NOT NULL,     -- sentence-transformers/all-MiniLM-L6-v2
    model_name    TEXT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (document_id, chunk_index)
);

CREATE INDEX IF NOT EXISTS idx_weather_embeddings_hnsw
    ON weather_embeddings
    USING hnsw (embedding vector_cosine_ops);

-- Optional, only needed if you turn on Lakebase Change Data Feed for these tables:
-- ALTER TABLE weather_documents REPLICA IDENTITY FULL;
-- ALTER TABLE weather_embeddings REPLICA IDENTITY FULL;
