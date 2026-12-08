"""Derived 13F tables (NF-R2): manager_quarter_13f (each manager's report for a quarter,
summarized, with its changes) and security_quarter_13f (each security's holders and their changes).

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-07 22:22:38.627639
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "manager_quarter_13f",
        sa.Column("manager_id", sa.BigInteger(), nullable=False),
        sa.Column("quarter", sa.Date(), nullable=False),
        sa.Column("filing_ids", postgresql.ARRAY(sa.BigInteger()), nullable=False),
        sa.Column("first_public", sa.Date(), nullable=False),
        sa.Column("last_public", sa.Date(), nullable=False),
        sa.Column("reported_value", sa.Double(), server_default="0", nullable=False),
        sa.Column("long_value", sa.Double(), server_default="0", nullable=False),
        sa.Column("positions", sa.Integer(), server_default="0", nullable=False),
        sa.Column("options", sa.Integer(), server_default="0", nullable=False),
        sa.Column("top10_weight", sa.Double(), nullable=True),
        sa.Column("has_previous", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("prev_long_value", sa.Double(), nullable=True),
        sa.Column("bought", sa.Double(), nullable=True),
        sa.Column("sold", sa.Double(), nullable=True),
        sa.Column("turnover", sa.Double(), nullable=True),
        sa.Column("new_positions", sa.Integer(), server_default="0", nullable=False),
        sa.Column("added", sa.Integer(), server_default="0", nullable=False),
        sa.Column("reduced", sa.Integer(), server_default="0", nullable=False),
        sa.Column("unchanged", sa.Integer(), server_default="0", nullable=False),
        sa.Column("sold_out", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "flags",
            postgresql.ARRAY(sa.String(length=32)),
            server_default=sa.text("'{}'::varchar[]"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["manager_id"],
            ["filer.id"],
            name=op.f("fk_manager_quarter_13f_manager_id_filer"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("manager_id", "quarter", name=op.f("pk_manager_quarter_13f")),
    )
    op.create_index(
        op.f("ix_manager_quarter_13f_quarter_long_value"),
        "manager_quarter_13f",
        ["quarter", "long_value"],
        unique=False,
    )
    op.create_table(
        "security_quarter_13f",
        sa.Column("quarter", sa.Date(), nullable=False),
        sa.Column("position_key", sa.Text(), nullable=False),
        sa.Column("kind", sa.String(length=4), nullable=False),
        sa.Column("cusip", sa.Text(), nullable=True),
        sa.Column("issuer_id", sa.BigInteger(), nullable=True),
        sa.Column("security_id", sa.BigInteger(), nullable=True),
        sa.Column("ticker", sa.String(length=16), nullable=True),
        sa.Column("name", sa.Text(), nullable=True),
        sa.Column("holders", sa.Integer(), server_default="0", nullable=False),
        sa.Column("prev_holders", sa.Integer(), server_default="0", nullable=False),
        sa.Column("new_holders", sa.Integer(), server_default="0", nullable=False),
        sa.Column("added", sa.Integer(), server_default="0", nullable=False),
        sa.Column("reduced", sa.Integer(), server_default="0", nullable=False),
        sa.Column("unchanged", sa.Integer(), server_default="0", nullable=False),
        sa.Column("sold_out", sa.Integer(), server_default="0", nullable=False),
        sa.Column("first_report", sa.Integer(), server_default="0", nullable=False),
        sa.Column("shares", sa.Double(), server_default="0", nullable=False),
        sa.Column("prev_shares", sa.Double(), server_default="0", nullable=False),
        sa.Column("value", sa.Double(), server_default="0", nullable=False),
        sa.Column("prev_value", sa.Double(), server_default="0", nullable=False),
        sa.Column("bought", sa.Double(), server_default="0", nullable=False),
        sa.Column("sold", sa.Double(), server_default="0", nullable=False),
        sa.Column("split_factor", sa.Double(), server_default="1", nullable=False),
        sa.Column(
            "flags",
            postgresql.ARRAY(sa.String(length=32)),
            server_default=sa.text("'{}'::varchar[]"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["issuer_id"],
            ["issuer.id"],
            name=op.f("fk_security_quarter_13f_issuer_id_issuer"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["security_id"],
            ["security.id"],
            name=op.f("fk_security_quarter_13f_security_id_security"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint(
            "quarter", "position_key", "kind", name=op.f("pk_security_quarter_13f")
        ),
    )
    op.create_index(
        op.f("ix_security_quarter_13f_issuer_id_quarter"),
        "security_quarter_13f",
        ["issuer_id", "quarter"],
        unique=False,
    )
    op.create_index(
        op.f("ix_security_quarter_13f_quarter_value"),
        "security_quarter_13f",
        ["quarter", "value"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_security_quarter_13f_quarter_value"), table_name="security_quarter_13f")
    op.drop_index(
        op.f("ix_security_quarter_13f_issuer_id_quarter"), table_name="security_quarter_13f"
    )
    op.drop_table("security_quarter_13f")
    op.drop_index(
        op.f("ix_manager_quarter_13f_quarter_long_value"), table_name="manager_quarter_13f"
    )
    op.drop_table("manager_quarter_13f")
