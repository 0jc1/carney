"""securities and daily prices

Adds ``security`` (issuers' listed shares and benchmark funds), ``price_series`` (provider, status and
checks per security), ``price_bar`` (daily bars as traded, with a total-return close) and
``corporate_action`` (splits and dividends).

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-07 11:25:16.229175
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "security",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("ticker", sa.String(length=16), nullable=False),
        sa.Column("issuer_id", sa.BigInteger(), nullable=True),
        sa.Column("name", sa.Text(), nullable=True),
        sa.Column("exchange", sa.String(length=16), nullable=True),
        sa.Column("ticker_source", sa.String(length=24), nullable=False),
        sa.Column("listed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("is_primary", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["issuer_id"],
            ["issuer.id"],
            name=op.f("fk_security_issuer_id_issuer"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_security")),
        sa.UniqueConstraint("ticker", name=op.f("uq_security_ticker")),
    )
    op.create_index(op.f("ix_security_issuer_id"), "security", ["issuer_id"], unique=False)
    op.create_table(
        "corporate_action",
        sa.Column("security_id", sa.BigInteger(), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("value", sa.Double(), nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.ForeignKeyConstraint(
            ["security_id"],
            ["security.id"],
            name=op.f("fk_corporate_action_security_id_security"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("security_id", "date", "kind", name=op.f("pk_corporate_action")),
    )
    op.create_table(
        "price_bar",
        sa.Column("security_id", sa.BigInteger(), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("open", sa.Double(), nullable=True),
        sa.Column("high", sa.Double(), nullable=True),
        sa.Column("low", sa.Double(), nullable=True),
        sa.Column("close", sa.Double(), nullable=False),
        sa.Column("volume", sa.BigInteger(), nullable=True),
        sa.Column("adj_close", sa.Double(), nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column(
            "flags",
            postgresql.ARRAY(sa.String(length=24)),
            server_default=sa.text("'{}'::varchar[]"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["security_id"],
            ["security.id"],
            name=op.f("fk_price_bar_security_id_security"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("security_id", "date", name=op.f("pk_price_bar")),
    )
    op.create_index(
        "ix_price_bar_flagged",
        "price_bar",
        ["security_id"],
        postgresql_where=sa.text("cardinality(flags) > 0"),
    )
    op.create_table(
        "price_series",
        sa.Column("security_id", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=True),
        sa.Column("first_date", sa.Date(), nullable=True),
        sa.Column("last_date", sa.Date(), nullable=True),
        sa.Column("bars", sa.Integer(), server_default="0", nullable=False),
        sa.Column("flagged_bars", sa.Integer(), server_default="0", nullable=False),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("succeeded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failures", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("trades_checked", sa.Integer(), server_default="0", nullable=False),
        sa.Column("trades_off", sa.Integer(), server_default="0", nullable=False),
        sa.Column("mismatch", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.ForeignKeyConstraint(
            ["security_id"],
            ["security.id"],
            name=op.f("fk_price_series_security_id_security"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("security_id", name=op.f("pk_price_series")),
    )


def downgrade() -> None:
    op.drop_table("price_series")
    op.drop_index("ix_price_bar_flagged", table_name="price_bar")
    op.drop_table("price_bar")
    op.drop_table("corporate_action")
    op.drop_index(op.f("ix_security_issuer_id"), table_name="security")
    op.drop_table("security")
