"""feed order and read-path indexes

Adds ``insider_txn.public_at``, the feed's sort key (acceptance time, or the start of the public
date in US Eastern time when unknown), indexes for the feed and company pages, and a partial index
on rows with data-quality flags for the status page.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-07 10:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("insider_txn", sa.Column("public_at", sa.DateTime(timezone=True)))
    op.execute(
        """
        UPDATE insider_txn AS t
        SET public_at = coalesce(
            f.accepted_at, f.public_date::timestamp AT TIME ZONE 'America/New_York'
        )
        FROM filing AS f
        WHERE f.id = t.filing_id
        """
    )
    op.alter_column("insider_txn", "public_at", nullable=False)
    op.drop_index("ix_insider_txn_public_date_id", table_name="insider_txn")
    op.create_index("ix_insider_txn_public_at_id", "insider_txn", ["public_at", "id"])
    op.create_index(
        "ix_insider_txn_issuer_id_public_at_id", "insider_txn", ["issuer_id", "public_at", "id"]
    )
    op.create_index(
        "ix_insider_txn_flagged",
        "insider_txn",
        ["id"],
        postgresql_where=sa.text("cardinality(flags) > 0"),
    )


def downgrade() -> None:
    op.drop_index("ix_insider_txn_flagged", table_name="insider_txn")
    op.drop_index("ix_insider_txn_issuer_id_public_at_id", table_name="insider_txn")
    op.drop_index("ix_insider_txn_public_at_id", table_name="insider_txn")
    op.create_index("ix_insider_txn_public_date_id", "insider_txn", ["public_date", "id"])
    op.drop_column("insider_txn", "public_at")
