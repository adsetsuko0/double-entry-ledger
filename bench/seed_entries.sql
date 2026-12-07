-- WARNING: wipes all tables and loads synthetic data for benchmarks only.
SET session_replication_role = replica;
TRUNCATE entries, transfers, idempotency_keys, accounts, api_clients RESTART IDENTITY CASCADE;

INSERT INTO api_clients (name, api_key_hash) VALUES ('seed', 'seed');
INSERT INTO accounts (client_id, currency, allow_negative)
VALUES (NULL, 'USD', true), (1, 'USD', false);

INSERT INTO transfers (client_id, idempotency_key, kind)
SELECT 1, 'seed-' || g, 'transfer' FROM generate_series(1, 500000) AS g;

INSERT INTO entries (transfer_id, account_id, amount, currency, balance_after)
SELECT t.id, v.account_id, v.amount, 'USD', 0
FROM transfers t
CROSS JOIN LATERAL (VALUES (1::bigint, -100::bigint), (2::bigint, 100::bigint))
    AS v(account_id, amount);

SET session_replication_role = DEFAULT;
ANALYZE;
