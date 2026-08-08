-- Benchmark: HNSW index vs. sequential scan on weather_embeddings
-- Run each block in the Lakebase SQL editor.
-- Uses an existing row's own embedding as the query vector (guaranteed to
-- be a real 384-dim vector, no manual literal needed, no dimension mismatch).

-- 1. Baseline: force a sequential scan (temporarily disable index usage)
SET enable_indexscan = off;
SET enable_bitmapscan = off;

EXPLAIN ANALYZE
SELECT d.location, e.chunk_text, 1 - (e.embedding <=> q.embedding) AS similarity
FROM weather_embeddings e
JOIN weather_documents d ON d.id = e.document_id
CROSS JOIN (SELECT embedding FROM weather_embeddings LIMIT 1) q
ORDER BY e.embedding <=> q.embedding
LIMIT 5;

-- 2. Reset and let Postgres use the HNSW index normally
RESET enable_indexscan;
RESET enable_bitmapscan;

EXPLAIN ANALYZE
SELECT d.location, e.chunk_text, 1 - (e.embedding <=> q.embedding) AS similarity
FROM weather_embeddings e
JOIN weather_documents d ON d.id = e.document_id
CROSS JOIN (SELECT embedding FROM weather_embeddings LIMIT 1) q
ORDER BY e.embedding <=> q.embedding
LIMIT 5;

-- What to look for in the EXPLAIN ANALYZE output:
--   Block 1 should show "Seq Scan" on weather_embeddings, with a higher
--   "Execution Time" as row count grows.
--   Block 2 should show "Index Scan using idx_weather_embeddings_hnsw",
--   with a lower Execution Time, especially once you have 500+ rows.
-- On small row counts (a few dozen rows), the two times will look nearly
-- identical -- HNSW's benefit shows up at scale, not on a handful of rows.