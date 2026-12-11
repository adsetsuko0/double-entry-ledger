"""audit log

Revision ID: e8d21f2c22ca
Revises: 8edf4e9e5a2f
Create Date: 2026-12-11 14:38:47.014595

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e8d21f2c22ca"
down_revision: str | Sequence[str] | None = "8edf4e9e5a2f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE audit_log (
            id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            occurred_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            client_id BIGINT NOT NULL REFERENCES api_clients (id),
            action TEXT NOT NULL,
            transfer_id BIGINT NOT NULL UNIQUE REFERENCES transfers (id),
            idempotency_key TEXT NOT NULL,
            request_id TEXT,
            actor TEXT NOT NULL DEFAULT 'api',
            details JSONB NOT NULL DEFAULT '{}',
            CONSTRAINT audit_log_action_valid
                CHECK (action IN ('transfer', 'reversal', 'hold', 'capture', 'void')),
            CONSTRAINT audit_log_actor_valid CHECK (actor IN ('api', 'agent'))
        )
    """)
    op.execute("CREATE INDEX audit_log_client_idx ON audit_log (client_id, id)")
    op.execute("""
        CREATE FUNCTION audit_log_forbid_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'audit_log is immutable, % is not allowed', TG_OP
                USING ERRCODE = 'restrict_violation';
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER audit_log_no_update_delete
        BEFORE UPDATE OR DELETE ON audit_log
        FOR EACH ROW EXECUTE FUNCTION audit_log_forbid_mutation()
    """)
    op.execute("""
        CREATE TRIGGER audit_log_no_truncate
        BEFORE TRUNCATE ON audit_log
        FOR EACH STATEMENT EXECUTE FUNCTION audit_log_forbid_mutation()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER audit_log_no_truncate ON audit_log")
    op.execute("DROP TRIGGER audit_log_no_update_delete ON audit_log")
    op.execute("DROP FUNCTION audit_log_forbid_mutation()")
    op.execute("DROP TABLE audit_log")
