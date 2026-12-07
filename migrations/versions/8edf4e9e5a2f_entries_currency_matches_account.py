"""entries currency matches account

Revision ID: 8edf4e9e5a2f
Revises: b5b3d4a642ae
Create Date: 2026-12-07 16:59:32.423473

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "8edf4e9e5a2f"
down_revision: str | Sequence[str] | None = "b5b3d4a642ae"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE accounts ADD CONSTRAINT accounts_id_currency_unique UNIQUE (id, currency)"
    )
    op.execute("""
        ALTER TABLE entries ADD CONSTRAINT entries_account_currency_fk
        FOREIGN KEY (account_id, currency) REFERENCES accounts (id, currency)
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE entries DROP CONSTRAINT entries_account_currency_fk")
    op.execute("ALTER TABLE accounts DROP CONSTRAINT accounts_id_currency_unique")
