# 0014. Statements and cursor pagination

Status: accepted

## Context
Clients need the history of an account and a list of their accounts. Histories grow
without bound, so a page must cost the same at any depth, and the pages must not shift
while new entries arrive. Day 4 measured the alternative: an OFFSET page at depth
400,000 cost about 255-286 ms against about 0.13 ms with a keyset condition
(docs/benchmarks.md, section 4).

## Decision
- `GET /v1/accounts/{id}/entries` returns the entries of one account, newest first,
  ordered by entry id, with keyset pagination: the cursor is the id of the last entry of
  the previous page and the query is `WHERE account_id = :a AND id < :cursor ORDER BY id
  DESC LIMIT :n`, served by the index `(account_id, id)`. One extra row is read to know
  whether another page exists, so there is never an empty last page.
- `GET /v1/accounts` lists the accounts of the caller by ascending id with the same kind
  of cursor, served by the new index `(client_id, id)`.
- The cursor is opaque (base64 of `{"id": N}`) and not signed: it carries only an id, and
  access to the account is checked on every request, so a forged cursor opens nothing.
  A malformed cursor gives 422 `invalid_cursor`.
- Page size is 1-200 (default 50). Filters: `kind` (`transfer`, `reversal`, `capture`)
  and a period `created_from` (inclusive) and `created_to` (exclusive); both bounds need
  a timezone and `created_from` must be earlier than `created_to` (422 `invalid_filter`).
- Someone else's account gives the same 404 as a missing one (ADR 0013).

## Consequences
- Keyset pagination avoids the depth-dependent scan cost of OFFSET pagination;
  actual query cost still depends on account size, filters, data distribution,
  and the execution plan chosen by PostgreSQL.
- Order is by entry id, not by `created_at`: `created_at` is the start time of the
  transaction, so concurrent writes can differ slightly between the two orders.
- A transaction that took a lower id but commits after a reader has passed it is not
  visible to that reader's later pages (usual for keyset pagination over a sequence).
- No total count and no jump to page N.
- Filters are applied on top of the id order; a selective filter on a long history can
  scan many entries before filling a page (not measured).
- The statement and the account list are read in a single transaction per request at the
  default isolation level, so the list is not a snapshot of the whole history.
- Day 15 benchmark validated the index and HTTP pagination against 1,000,000
  entries (100,000 entries in the large account). Walking the full statement
  returned all 100,000 ids in 500 pages of 200 entries, matching the database
  exactly. Across four runs, full-statement latency was p50 13.87-14.62 ms,
  p95 18.22-20.71 ms, and p99 27.22-39.75 ms.
- For a regular account with about 40 entries, the `(account_id, id)` index
  reduced measured query time from 42.0-60.0 ms to 0.114-0.122 ms.
  For the large account, PostgreSQL chose the primary-key index
  (`entries_pkey`) both with and without the additional index.
- The HTTP benchmark fetched the first page for 2,000 random regular accounts
  at 83-84 transactions per second, with p50 10.97-11.20 ms,
  p95 15.15-16.11 ms, and p99 21.32-29.00 ms. No unexpected HTTP statuses
  occurred.

## Alternatives considered
- OFFSET pagination: cost grows with the depth and pages shift under writes.
- Cursor over `(created_at, id)`: needs a wider index and a more complex condition, and
  buys little because ids already follow the write order.
- Signed or encrypted cursors: protect nothing here, since the id is not secret.
- Page numbers: do not survive concurrent writes.
