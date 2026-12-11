"""holds

Revision ID: a853a6217d99
Revises: e8d21f2c22ca
Create Date: 2026-12-11 15:13:15.374568

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a853a6217d99"
down_revision: str | Sequence[str] | None = "e8d21f2c22ca"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Money reserved by active holds; available balance = balance - held.
    op.execute("ALTER TABLE accounts ADD COLUMN held BIGINT NOT NULL DEFAULT 0")
    op.execute("ALTER TABLE accounts ADD CONSTRAINT accounts_held_non_negative CHECK (held >= 0)")
    op.execute(
        "ALTER TABLE accounts ADD CONSTRAINT accounts_available_non_negative "
        "CHECK (allow_negative OR balance - held >= 0)"
    )
    op.execute("""
        CREATE TABLE holds (
            id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            client_id BIGINT NOT NULL REFERENCES api_clients (id),
            source_account_id BIGINT NOT NULL,
            destination_account_id BIGINT NOT NULL,
            currency CHAR(3) NOT NULL,
            amount BIGINT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            hold_transfer_id BIGINT NOT NULL UNIQUE REFERENCES transfers (id),
            settle_transfer_id BIGINT UNIQUE REFERENCES transfers (id),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            settled_at TIMESTAMPTZ,
            CONSTRAINT holds_amount_positive CHECK (amount > 0),
            CONSTRAINT holds_status_valid
                CHECK (status IN ('active', 'captured', 'voided')),
            CONSTRAINT holds_accounts_differ
                CHECK (source_account_id <> destination_account_id),
            CONSTRAINT holds_settle_transfer_consistent
                CHECK ((status = 'active') = (settle_transfer_id IS NULL)),
            CONSTRAINT holds_settled_at_consistent
                CHECK ((status = 'active') = (settled_at IS NULL)),
            CONSTRAINT holds_source_fk FOREIGN KEY (source_account_id, currency)
                REFERENCES accounts (id, currency),
            CONSTRAINT holds_destination_fk FOREIGN KEY (destination_account_id, currency)
                REFERENCES accounts (id, currency)
        )
    """)
    op.execute(
        "CREATE INDEX holds_source_active_idx ON holds (source_account_id) WHERE status = 'active'"
    )
    op.execute("""
        CREATE FUNCTION holds_forbid_changes() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'holds cannot be deleted'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            IF OLD.status <> 'active' THEN
                RAISE EXCEPTION 'a settled hold cannot be changed'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            IF NEW.client_id <> OLD.client_id
               OR NEW.source_account_id <> OLD.source_account_id
               OR NEW.destination_account_id <> OLD.destination_account_id
               OR NEW.currency <> OLD.currency
               OR NEW.amount <> OLD.amount
               OR NEW.hold_transfer_id <> OLD.hold_transfer_id THEN
                RAISE EXCEPTION 'the terms of a hold cannot be changed'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN NEW;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER holds_guard
        BEFORE UPDATE OR DELETE ON holds
        FOR EACH ROW EXECUTE FUNCTION holds_forbid_changes()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER holds_guard ON holds")
    op.execute("DROP FUNCTION holds_forbid_changes()")
    op.execute("DROP TABLE holds")
    op.execute("ALTER TABLE accounts DROP CONSTRAINT accounts_available_non_negative")
    op.execute("ALTER TABLE accounts DROP CONSTRAINT accounts_held_non_negative")
    op.execute("ALTER TABLE accounts DROP COLUMN held")
