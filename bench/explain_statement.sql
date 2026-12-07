-- Account 2 owns 500k entries (every even entry id).

-- A. First page, with index
EXPLAIN (ANALYZE, BUFFERS)
SELECT id, transfer_id, amount, balance_after, created_at
FROM entries WHERE account_id = 2 ORDER BY id DESC LIMIT 50;

-- B. Deep page via OFFSET, with index
EXPLAIN (ANALYZE, BUFFERS)
SELECT id, transfer_id, amount, balance_after, created_at
FROM entries WHERE account_id = 2 ORDER BY id DESC LIMIT 50 OFFSET 400000;

-- C. Same position via keyset (cursor), with index
EXPLAIN (ANALYZE, BUFFERS)
SELECT id, transfer_id, amount, balance_after, created_at
FROM entries WHERE account_id = 2 AND id < 200000 ORDER BY id DESC LIMIT 50;

-- D. Deep page via keyset WITHOUT the index (rolled back afterwards)
BEGIN;
DROP INDEX entries_account_id_id_idx;
EXPLAIN (ANALYZE, BUFFERS)
SELECT id, transfer_id, amount, balance_after, created_at
FROM entries WHERE account_id = 2 AND id < 200000 ORDER BY id DESC LIMIT 50;
ROLLBACK;
