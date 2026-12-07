"""add integrity triggers

Revision ID: b5b3d4a642ae
Revises: 2d8a32924b85
Create Date: 2026-12-07 16:41:42.657485

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b5b3d4a642ae"
down_revision: str | Sequence[str] | None = "2d8a32924b85"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Immutability: forbid UPDATE, DELETE and TRUNCATE on entries
    op.execute("""
        CREATE FUNCTION entries_forbid_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'entries are immutable, % is not allowed', TG_OP
                USING ERRCODE = 'restrict_violation';
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER entries_no_update_delete
        BEFORE UPDATE OR DELETE ON entries
        FOR EACH ROW EXECUTE FUNCTION entries_forbid_mutation()
    """)
    op.execute("""
        CREATE TRIGGER entries_no_truncate
        BEFORE TRUNCATE ON entries
        FOR EACH STATEMENT EXECUTE FUNCTION entries_forbid_mutation()
    """)

    # Double entry: entries of one transfer sum to zero per currency at COMMIT
    op.execute("""
        CREATE FUNCTION entries_check_zero_sum() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
            total BIGINT;
        BEGIN
            SELECT COALESCE(SUM(amount), 0) INTO total
            FROM entries
            WHERE transfer_id = NEW.transfer_id AND currency = NEW.currency;
            IF total <> 0 THEN
                RAISE EXCEPTION 'entries of transfer % do not sum to zero in %',
                    NEW.transfer_id, NEW.currency
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NULL;
        END;
        $$
    """)
    op.execute("""
        CREATE CONSTRAINT TRIGGER entries_zero_sum
        AFTER INSERT ON entries
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION entries_check_zero_sum()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER entries_zero_sum ON entries")
    op.execute("DROP FUNCTION entries_check_zero_sum()")
    op.execute("DROP TRIGGER entries_no_truncate ON entries")
    op.execute("DROP TRIGGER entries_no_update_delete ON entries")
    op.execute("DROP FUNCTION entries_forbid_mutation()")
