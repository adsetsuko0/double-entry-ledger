# ADR 0007: Transfer Service and Transaction Boundaries

- **Status:** Accepted
- **Date:** 2026-12-08

## Context

The ledger needs a service layer that transfers funds between two accounts while preserving financial integrity.

A transfer must:
- Be atomic: either all database changes succeed or none of them do.
- Prevent concurrent transfers from causing an account to overspend.
- Avoid deadlocks when concurrent transfers lock the same accounts in opposite directions.
- Create balanced double-entry records.
- Preserve the account balance and entry history consistently.

The service will use the existing PostgreSQL schema and integrity triggers.

## Decisions

### 1. Database access

Use SQLAlchemy 2.0 async.

Use ORM models for reading and creating accounts. Implement the transfer operation using explicit SQL expressions, including `SELECT ... FOR UPDATE` and `UPDATE ... RETURNING`.

This keeps locking order, balance updates, and transaction boundaries visible in the service code.

### 2. Account locking

Lock all accounts involved in a transfer using one query:

`SELECT ... FROM accounts WHERE id = ANY(:ids) ORDER BY id FOR UPDATE`

Accounts are always locked in ascending ID order.

Consistent lock ordering prevents the classic deadlock scenario where two concurrent transfers attempt to lock the same accounts in opposite orders.

### 3. Balance updates

Calculate balances in PostgreSQL:

`UPDATE accounts SET balance = balance + :delta WHERE id = :account_id RETURNING balance`

The returned balance is used as `balance_after` when creating the corresponding ledger entry.

Balances are not calculated in Python.

### 4. Transaction boundary

Each transfer runs inside one database transaction.

The transfer service owns the transaction and commits only after all account updates and ledger entries have been created.

If any operation fails, the transaction is rolled back.

The deferred zero-sum constraint trigger may raise an integrity error at commit time. Such errors must be handled and translated into a domain-level error where appropriate.

### 5. Idempotency

The service accepts an `idempotency_key` and stores it with the transfer.

Full idempotency behavior, including replaying the original response for repeated requests, is deferred to Stage 3.

### 6. Account ownership

Account ownership checks (BOLA protection) are out of scope for this stage.

They will be implemented together with authentication and API endpoints in Stage 5.

## Consequences

- The service provides an atomic transfer operation backed by PostgreSQL transactions.
- Sorted row locking provides a consistent locking order for transfers.
- PostgreSQL performs balance arithmetic, avoiding read-modify-write races in application code.
- Database integrity triggers provide a final consistency check at transaction commit.
- Idempotency is not fully guaranteed until Stage 3.
- Account ownership must not be assumed or enforced by this service until Stage 5.
