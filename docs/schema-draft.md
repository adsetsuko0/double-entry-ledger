# Data schema draft

## api_clients
- id (PK), name, api_key_hash (UNIQUE), created_at

## accounts
- id (PK), client_id (FK -> api_clients), currency (CHAR(3)),
  balance (BIGINT, default 0), allow_negative (BOOLEAN, default false),
  created_at
- CHECK: allow_negative OR balance >= 0

## transfers
- id (PK), client_id (FK), idempotency_key,
  kind (transfer / reversal / hold / capture / void),
  reverses_transfer_id (FK -> transfers, nullable), created_at
- UNIQUE (client_id, idempotency_key)
- UNIQUE (reverses_transfer_id): at most one reversal per transfer

## entries
- id (PK), transfer_id (FK), account_id (FK),
  amount (BIGINT), currency (CHAR(3)), balance_after (BIGINT), created_at
- CHECK: amount <> 0
- Trigger: forbid UPDATE and DELETE
- Deferred constraint trigger: sum of amount per transfer_id and currency
  equals 0 at COMMIT

## idempotency_keys
- client_id, key, request_hash, response (JSONB), created_at
- PK (client_id, key)
