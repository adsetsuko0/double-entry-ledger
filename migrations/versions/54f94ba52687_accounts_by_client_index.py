"""accounts by client index

Revision ID: 54f94ba52687
Revises: a853a6217d99
Create Date: 2026-12-15 09:57:49.938071

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "54f94ba52687"
down_revision: str | Sequence[str] | None = "a853a6217d99"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The list of a client's accounts is read by (client_id, id); a foreign key does not
    # create an index in PostgreSQL.
    op.execute("CREATE INDEX accounts_client_id_id_idx ON accounts (client_id, id)")


def downgrade() -> None:
    op.execute("DROP INDEX accounts_client_id_id_idx")
