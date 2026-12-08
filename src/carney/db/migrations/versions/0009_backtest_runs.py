"""Backtest runs (BT-7, BT-13): strategy_run (each run, kept for good, with its parameters,
progress, the data it saw and its report), run_trade and run_equity_point.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-08 09:05:33.834023
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "strategy_run",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("strategy", sa.String(length=64), nullable=False),
        sa.Column(
            "params",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("variant", sa.String(length=64), nullable=False),
        sa.Column("start", sa.Date(), nullable=False),
        sa.Column("end", sa.Date(), nullable=True),
        sa.Column("holdout_from", sa.Date(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="queued", nullable=False),
        sa.Column("progress", sa.Double(), server_default="0", nullable=False),
        sa.Column("stage", sa.String(length=64), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("triggered_by", sa.String(length=16), server_default="ui", nullable=False),
        sa.Column("job_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "metrics",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "yearly",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "bias",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_strategy_run")),
    )
    op.create_index(op.f("ix_strategy_run_status"), "strategy_run", ["status"], unique=False)
    op.create_index(
        op.f("ix_strategy_run_strategy_created_at"),
        "strategy_run",
        ["strategy", "created_at"],
        unique=False,
    )
    op.create_table(
        "run_equity_point",
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("series", sa.String(length=16), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("equity", sa.Double(), nullable=False),
        sa.Column("cash", sa.Double(), nullable=True),
        sa.Column("exposure", sa.Double(), nullable=True),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["strategy_run.id"],
            name=op.f("fk_run_equity_point_run_id_strategy_run"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("run_id", "series", "date", name=op.f("pk_run_equity_point")),
    )
    op.create_table(
        "run_trade",
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("security_id", sa.BigInteger(), nullable=False),
        sa.Column("ticker", sa.String(length=16), nullable=True),
        sa.Column("label", sa.Text(), nullable=True),
        sa.Column("ref", sa.Text(), nullable=True),
        sa.Column("entry_date", sa.Date(), nullable=False),
        sa.Column("exit_date", sa.Date(), nullable=True),
        sa.Column("invested", sa.Double(), nullable=False),
        sa.Column("proceeds", sa.Double(), nullable=False),
        sa.Column("ret", sa.Double(), nullable=True),
        sa.Column("exit_reason", sa.String(length=16), nullable=False),
        sa.Column("days", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["strategy_run.id"],
            name=op.f("fk_run_trade_run_id_strategy_run"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("run_id", "seq", name=op.f("pk_run_trade")),
    )


def downgrade() -> None:
    op.drop_table("run_trade")
    op.drop_table("run_equity_point")
    op.drop_index(op.f("ix_strategy_run_strategy_created_at"), table_name="strategy_run")
    op.drop_index(op.f("ix_strategy_run_status"), table_name="strategy_run")
    op.drop_table("strategy_run")
