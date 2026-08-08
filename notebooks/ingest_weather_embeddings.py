"""
Weather embeddings ingestion script.

Self-contained ETL, run as a plain Python script or imported into a
Databricks notebook cell. Deliberately does NOT use spark.write.jdbc (Spark
JDBC writes are not reliable against Lakebase in this environment) - all
reads and writes go through psycopg2 via lakebase.get_connection(), matching
the rest of this app.

What it does:
    1. Reads rows from weather_documents that don't have embeddings yet.
    2. Chunks narrative_text using a sliding window (CHUNK_SIZE / CHUNK_OVERLAP).
    3. Embeds each chunk with sentence-transformers/all-MiniLM-L6-v2 (384-dim).
    4. Batch-writes rows into weather_embeddings via execute_values, casting
       the embedding to vector(384) with %s::vector.

Run locally / manually:
    python notebooks/ingest_weather_embeddings.py

Run as a scheduled Databricks Workflow: point a Notebook/Python task at this
file, same pattern as notebooks/ingest_ticker_news_embeddings.py, just
without the Spark cluster requirement - a small serverless/job cluster is
enough since there's no spark.write.jdbc step.
"""

import logging
import os

from psycopg2.extras import execute_values
from sentence_transformers import SentenceTransformer

import lakebase

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("ingest-weather-embeddings")

WEATHER_DOCS_TABLE = os.environ.get("WEATHER_DOCS_TABLE", "weather_documents")
WEATHER_EMBEDDINGS_TABLE = os.environ.get("WEATHER_EMBEDDINGS_TABLE", "weather_embeddings")
EMBEDDING_MODEL_NAME = os.environ.get("EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2")

# Matches the reference ticker-news pipeline's chunking parameters so both
# pipelines stay consistent. Most NWS alert/forecast text is well under 800
# chars, so in practice most documents produce exactly one chunk - chunking
# mainly matters for combined alert description + instruction text.
CHUNK_SIZE = int(os.environ.get("WEATHER_CHUNK_SIZE", 800))
CHUNK_OVERLAP = int(os.environ.get("WEATHER_CHUNK_OVERLAP", 100))

BATCH_SIZE = int(os.environ.get("WEATHER_EMBED_BATCH_SIZE", 64))


def chunk_text(text: str, chunk_size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[str]:
    """Sliding-window chunker. Returns [text] unchanged if it already fits."""
    text = (text or "").strip()
    if not text:
        return []
    if len(text) <= chunk_size:
        return [text]

    chunks = []
    start = 0
    step = max(chunk_size - overlap, 1)
    while start < len(text):
        chunks.append(text[start : start + chunk_size])
        start += step
    return chunks


def fetch_unembedded_documents() -> list[dict]:
    """
    Documents in weather_documents with no rows yet in weather_embeddings.
    (Re-running this script is therefore safe/idempotent for new documents;
    it won't re-embed documents it's already processed.)
    """
    return lakebase.run_query(
        f"""
        SELECT d.id, d.narrative_text
        FROM {WEATHER_DOCS_TABLE} d
        LEFT JOIN {WEATHER_EMBEDDINGS_TABLE} e ON e.document_id = d.id
        WHERE e.id IS NULL
          AND d.narrative_text IS NOT NULL
          AND length(trim(d.narrative_text)) > 0
        """
    )


def embed_and_write(model: SentenceTransformer, documents: list[dict]) -> int:
    """Chunk + embed a batch of documents, batch-write into weather_embeddings."""
    rows_to_insert = []  # (document_id, chunk_index, chunk_text, embedding_literal, model_name)

    for doc in documents:
        chunks = chunk_text(doc["narrative_text"])
        if not chunks:
            continue
        embeddings = model.encode(chunks)
        for idx, (chunk, embedding) in enumerate(zip(chunks, embeddings)):
            embedding_literal = "[" + ",".join(repr(float(x)) for x in embedding) + "]"
            rows_to_insert.append(
                (doc["id"], idx, chunk, embedding_literal, EMBEDDING_MODEL_NAME)
            )

    if not rows_to_insert:
        return 0

    with lakebase.get_connection() as conn:
        with conn.cursor() as cur:
            execute_values(
                cur,
                f"""
                INSERT INTO {WEATHER_EMBEDDINGS_TABLE}
                    (document_id, chunk_index, chunk_text, embedding, model_name)
                VALUES %s
                ON CONFLICT (document_id, chunk_index) DO UPDATE
                SET chunk_text = EXCLUDED.chunk_text,
                    embedding = EXCLUDED.embedding,
                    model_name = EXCLUDED.model_name
                """,
                rows_to_insert,
                template="(%s, %s, %s, %s::vector, %s)",
            )
        conn.commit()

    return len(rows_to_insert)


def main():
    logger.info("Loading embedding model: %s", EMBEDDING_MODEL_NAME)
    model = SentenceTransformer(EMBEDDING_MODEL_NAME)

    documents = fetch_unembedded_documents()
    logger.info("Found %d unembedded weather documents", len(documents))
    if not documents:
        return

    total_chunks = 0
    for i in range(0, len(documents), BATCH_SIZE):
        batch = documents[i : i + BATCH_SIZE]
        written = embed_and_write(model, batch)
        total_chunks += written
        logger.info(
            "Embedded batch %d-%d (%d docs) -> %d chunk rows",
            i,
            i + len(batch),
            len(batch),
            written,
        )

    logger.info(
        "Done. Embedded %d documents into %d chunk rows in %s.",
        len(documents),
        total_chunks,
        WEATHER_EMBEDDINGS_TABLE,
    )


if __name__ == "__main__":
    main()
