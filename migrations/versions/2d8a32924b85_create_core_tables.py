"""create core tables

Revision ID: 2d8a32924b85
Revises:
Create Date: 2026-12-07 08:44:49.895257

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "2d8a32924b85"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE api_clients (
            id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            name TEXT NOT NULL,
            api_key_hash TEXT NOT NULL UNIQUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TABLE accounts (
            id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            client_id BIGINT REFERENCES api_clients (id),
            currency CHAR(3) NOT NULL,
            balance BIGINT NOT NULL DEFAULT 0,
            allow_negative BOOLEAN NOT NULL DEFAULT false,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT accounts_currency_format CHECK (currency ~ '^[A-Z]{3}$'),
            CONSTRAINT accounts_balance_non_negative
                CHECK (allow_negative OR balance >= 0),
            -- system accounts have no client and may go negative
            CONSTRAINT accounts_system_allows_negative
                CHECK (client_id IS NOT NULL OR allow_negative)
        )
    """)
    op.execute("""
        CREATE TABLE transfers (
            id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            client_id BIGINT NOT NULL REFERENCES api_clients (id),
            idempotency_key TEXT NOT NULL,
            kind TEXT NOT NULL,
            reverses_transfer_id BIGINT REFERENCES transfers (id),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT transfers_kind_valid
                CHECK (kind IN ('transfer', 'reversal', 'hold', 'capture', 'void')),
            CONSTRAINT transfers_idempotency_unique
                UNIQUE (client_id, idempotency_key),
            CONSTRAINT transfers_one_reversal UNIQUE (reverses_transfer_id),
            CONSTRAINT transfers_reversal_reference
                CHECK ((kind = 'reversal') = (reverses_transfer_id IS NOT NULL))
        )
    """)
    op.execute("""
        CREATE TABLE entries (
            id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            transfer_id BIGINT NOT NULL REFERENCES transfers (id),
            account_id BIGINT NOT NULL REFERENCES accounts (id),
            amount BIGINT NOT NULL,
            currency CHAR(3) NOT NULL,
            balance_after BIGINT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT entries_amount_nonzero CHECK (amount <> 0)
        )
    """)
    op.execute("CREATE INDEX entries_account_id_id_idx ON entries (account_id, id)")
    op.execute("CREATE INDEX entries_transfer_id_idx ON entries (transfer_id)")
    op.execute("""
        CREATE TABLE idempotency_keys (
            client_id BIGINT NOT NULL REFERENCES api_clients (id),
            key TEXT NOT NULL,
            request_hash TEXT NOT NULL,
            response JSONB,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (client_id, key)
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE idempotency_keys")
    op.execute("DROP TABLE entries")
    op.execute("DROP TABLE transfers")
    op.execute("DROP TABLE accounts")
    op.execute("DROP TABLE api_clients")
