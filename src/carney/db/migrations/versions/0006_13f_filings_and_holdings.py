"""13F filings and holdings

Adds ``filing_13f`` (cover and summary pages of each 13F filing, and how it fits with its
amendments), ``holding_13f`` (information table rows as reported) and ``quarter_13f`` (rebuild
bookkeeping for the derived 13F tables).

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-07 14:11:33.546728
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "quarter_13f",
        sa.Column("quarter", sa.Date(), nullable=False),
        sa.Column("dirty_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rebuilt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("split_fingerprint", sa.String(length=64), nullable=True),
        sa.Column("managers", sa.Integer(), server_default="0", nullable=False),
        sa.Column("filings", sa.Integer(), server_default="0", nullable=False),
        sa.Column("holdings", sa.BigInteger(), server_default="0", nullable=False),
        sa.PrimaryKeyConstraint("quarter", name=op.f("pk_quarter_13f")),
    )
    op.create_table(
        "filing_13f",
        sa.Column("filing_id", sa.BigInteger(), nullable=False),
        sa.Column("manager_id", sa.BigInteger(), nullable=False),
        sa.Column("quarter", sa.Date(), nullable=False),
        sa.Column("report_type", sa.String(length=16), nullable=False),
        sa.Column("is_amendment", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("amendment_no", sa.SmallInteger(), nullable=True),
        sa.Column("amendment_type", sa.String(length=16), nullable=True),
        sa.Column("effective_type", sa.String(length=16), nullable=True),
        sa.Column("effective_from", sa.Date(), nullable=True),
        sa.Column("effective_to", sa.Date(), nullable=True),
        sa.Column("entry_total", sa.Integer(), nullable=True),
        sa.Column("value_total", sa.BigInteger(), nullable=True),
        sa.Column("confidential_omitted", sa.Boolean(), nullable=True),
        sa.Column("other_included_count", sa.Integer(), nullable=True),
        sa.Column(
            "included_managers",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "other_managers",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("file_number", sa.String(length=32), nullable=True),
        sa.Column("crd_number", sa.String(length=32), nullable=True),
        sa.Column("sec_file_number", sa.String(length=32), nullable=True),
        sa.Column("value_unit", sa.Integer(), nullable=False),
        sa.Column("unit_fix", sa.Double(), server_default=sa.text("1"), nullable=False),
        sa.Column("row_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("value_sum", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column(
            "flags",
            postgresql.ARRAY(sa.String(length=32)),
            server_default=sa.text("'{}'::varchar[]"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["filing_id"],
            ["filing.id"],
            name=op.f("fk_filing_13f_filing_id_filing"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["manager_id"], ["filer.id"], name=op.f("fk_filing_13f_manager_id_filer")
        ),
        sa.PrimaryKeyConstraint("filing_id", name=op.f("pk_filing_13f")),
    )
    op.create_index(
        op.f("ix_filing_13f_manager_id_quarter"),
        "filing_13f",
        ["manager_id", "quarter"],
        unique=False,
    )
    op.create_index(
        op.f("ix_filing_13f_quarter_report_type"),
        "filing_13f",
        ["quarter", "report_type"],
        unique=False,
    )
    op.create_table(
        "holding_13f",
        sa.Column("filing_id", sa.BigInteger(), nullable=False),
        sa.Column("row_no", sa.Integer(), nullable=False),
        sa.Column("quarter", sa.Date(), nullable=False),
        sa.Column("cusip", sa.Text(), nullable=True),
        sa.Column("cusip_reported", sa.Text(), nullable=True),
        sa.Column("figi", sa.Text(), nullable=True),
        sa.Column("name", sa.Text(), nullable=True),
        sa.Column("title_of_class", sa.Text(), nullable=True),
        sa.Column("value", sa.BigInteger(), nullable=True),
        sa.Column("amount", sa.BigInteger(), nullable=True),
        sa.Column("amount_type", sa.String(length=3), nullable=True),
        sa.Column("put_call", sa.String(length=4), nullable=True),
        sa.Column("discretion", sa.String(length=4), nullable=True),
        sa.Column("other_managers", sa.Text(), nullable=True),
        sa.Column("voting_sole", sa.BigInteger(), nullable=True),
        sa.Column("voting_shared", sa.BigInteger(), nullable=True),
        sa.Column("voting_none", sa.BigInteger(), nullable=True),
        sa.Column("flags", postgresql.ARRAY(sa.String(length=24)), nullable=True),
        sa.ForeignKeyConstraint(
            ["filing_id"],
            ["filing_13f.filing_id"],
            name=op.f("fk_holding_13f_filing_id_filing_13f"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("filing_id", "row_no", name=op.f("pk_holding_13f")),
    )
    op.create_index(
        op.f("ix_holding_13f_cusip_quarter"), "holding_13f", ["cusip", "quarter"], unique=False
    )
    op.create_index(
        "ix_holding_13f_quarter_brin",
        "holding_13f",
        ["quarter"],
        unique=False,
        postgresql_using="brin",
    )


def downgrade() -> None:
    op.drop_index("ix_holding_13f_quarter_brin", table_name="holding_13f", postgresql_using="brin")
    op.drop_index(op.f("ix_holding_13f_cusip_quarter"), table_name="holding_13f")
    op.drop_table("holding_13f")
    op.drop_index(op.f("ix_filing_13f_quarter_report_type"), table_name="filing_13f")
    op.drop_index(op.f("ix_filing_13f_manager_id_quarter"), table_name="filing_13f")
    op.drop_table("filing_13f")
    op.drop_table("quarter_13f")
