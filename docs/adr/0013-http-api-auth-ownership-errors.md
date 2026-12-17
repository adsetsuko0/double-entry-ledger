# 0013. HTTP API: authentication, ownership and errors

Status: accepted

## Context

The services trust their callers: they enforce business rules but do not
identify or authorize the caller. Exposing them over HTTP requires
authentication, object-level authorization, and predictable error responses.

The API must prevent clients from accessing or modifying objects owned by
other clients (Broken Object Level Authorization, BOLA), avoid leaking object
existence through error responses, and reject malformed or excessively large
input before it reaches the database.

## Decision

- **Authentication:** `Authorization: Bearer <key>`. API keys contain 256 bits
  of randomness and use the `lk_` prefix. Only the SHA-256 hash is stored in
  `api_clients.api_key_hash`. Missing, malformed, and unknown keys receive
  the same 401 response. A key is created with
  `python -m ledger.cli create-client` and displayed only once.

- **Ownership is checked in the API layer.** The API uses `ensure_owned`,
  `get_account_view`, `get_transfer_view`, and the existing client checks
  for reversals. Ownership checks do not belong in the service layer:
  internal operations such as demo funding and benchmarks use system
  accounts and must remain independent of HTTP authorization.

- **Account ownership is immutable in the current data model.** The API has
  no operation that transfers an account to another client. Therefore,
  checking ownership before an operation is safe under the current model.

- **Transfer authorization:** both source and destination accounts must
  belong to the authenticated client. System accounts are never directly
  accessible through the HTTP API.

- **Object existence is not disclosed:** requests for another client's
  object and requests for a nonexistent object return the same 404 response.
  This prevents clients from probing IDs to discover other clients' objects.

- **Strict request bodies:** unknown fields are rejected. Clients cannot
  set internal account properties such as `allow_negative` through mass
  assignment. Integers are not coerced: strings, fractional numbers, and
  booleans are rejected where strict integers are required. Amounts are
  limited to `10^15`, and IDs to the PostgreSQL BIGINT range. Invalid or
  oversized input is rejected with 422 rather than being passed to the
  database.

- **Idempotency:** `Idempotency-Key` is required for state-changing requests.
  It must contain 1–255 printable ASCII characters. A successful replay
  returns 201 with the stored response body and the
  `Idempotent-Replayed: true` header.

- **Uniform error format:** errors use the envelope
  `{"error": {"code", "message"}}`. This applies to domain errors and HTTP
  401, 404, 405, 422, and 500 responses. Validation errors include a
  `fields` list that does not echo submitted values. Internal details are
  not exposed in 500 responses.

- **Request ID:** `X-Request-ID` is accepted from the client only when it
  matches `[A-Za-z0-9._-]{1,64}`. Otherwise, the API generates a new ID.
  The selected ID is returned in the response and stored in the audit log.
  Request IDs are correlation identifiers, not idempotency keys; their
  uniqueness is not guaranteed by the API.

## Consequences

- Foreign and nonexistent objects are indistinguishable to API clients.
  Tests exercise both cases and require identical responses and no
  database changes.

- Authorization is centralized in the API layer and verified by tests
  and mutation testing (`docs/benchmarks.md`). A test checks that every
  `/v1` operation declares the expected security scheme, helping detect
  endpoints that omit authentication.

- IDs remain sequential and guessable. Ownership checks prevent access
  to other clients' objects; opaque IDs were deliberately deferred.

- Account creation does not currently require an idempotency key. A
  retried account-creation request can therefore create a second account.

- There is no application-level rate limiting. Abuse protection and
  key lifecycle management are deferred.

- API keys cannot currently be rotated or revoked through the API.
  Each client has one key.

- Authentication and ownership checks protect the HTTP boundary.
  Internal service calls remain responsible for enforcing business
  invariants independently of HTTP authorization.

## Alternatives considered

- **JWT or sessions:** there are no user accounts or login flow. A
  static API key is sufficient for the current client-to-service model.

- **Slow password hashing for API keys:** keys have high random entropy,
  so a deliberately slow password hash would add request-processing cost
  without a meaningful security benefit for this use case.

- **403 for foreign objects:** this would reveal that the requested object
  exists. Returning the same 404 as for a missing object avoids that leak.

- **Ownership checks inside services:** this would couple business logic
  to HTTP client identity, break internal flows using system accounts,
  and duplicate authorization logic.

- **Opaque UUID IDs:** these would make enumeration harder but require a
  broader change. They were deferred because ownership checks provide
  the actual access-control boundary.



## Update (day 15)

Holds are exposed through the HTTP API:
- `POST /v1/holds` creates a hold (201). Both accounts must belong to the
  caller, as with a transfer.
- `POST /v1/holds/{id}/capture` and
  `POST /v1/holds/{id}/void` return 200 and change the state of an existing
  hold.
- `GET /v1/holds/{id}` retrieves a hold. A hold belonging to another client
  is reported as not found.

Idempotency-Key replays return the original response status and include
`Idempotent-Replayed: true`.

Every `/v1` operation documents 401 and 422 using the common error format.
Operations accepting an `Idempotency-Key` also document 409. The OpenAPI
snapshot is stored in `docs/openapi.json` and checked by a freshness test.

Rate limiting is deferred: an in-memory limiter works per process, so the
effective limit would multiply with the number of workers.


## Update (day 18)
Rate limiting is implemented, see ADR 0017.
