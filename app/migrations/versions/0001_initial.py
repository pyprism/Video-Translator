"""Initial schema: items, translations, shares.

Revision ID: 0001
Revises:
Create Date: 2026-11-28
"""
from alembic import op
import sqlalchemy as sa

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def tables() -> list[sa.Table]:
    meta = sa.MetaData()
    return [
        sa.Table(
            "items", meta,
            sa.Column("id", sa.Text(), primary_key=True),
            sa.Column("kind", sa.Text(), nullable=False),
            sa.Column("name", sa.Text(), nullable=False),
            sa.Column("filename", sa.Text(), nullable=False),
            sa.Column("size", sa.Integer(), nullable=False),
            sa.Column("created", sa.REAL(), nullable=False),
        ),
        sa.Table(
            "translations", meta,
            sa.Column("id", sa.Text(), primary_key=True),
            sa.Column("item_id", sa.Text(), sa.ForeignKey("items.id", ondelete="CASCADE"), nullable=False),
            sa.Column("lang", sa.Text(), nullable=False),
            sa.Column("filename", sa.Text(), nullable=False),
            sa.Column("status", sa.Text(), nullable=False),
            sa.Column("stage", sa.Text(), nullable=False),
            sa.Column("progress", sa.REAL(), server_default=sa.text("0"), nullable=False),
            sa.Column("error", sa.Text()),
            sa.Column("segments", sa.Text()),
            sa.Column("created", sa.REAL(), nullable=False),
        ),
        sa.Table(
            "shares", meta,
            sa.Column("token", sa.Text(), primary_key=True),
            sa.Column("item_id", sa.Text(), sa.ForeignKey("items.id", ondelete="CASCADE"), nullable=False),
            sa.Column("translation_id", sa.Text(), sa.ForeignKey("translations.id", ondelete="CASCADE")),
            sa.Column("created", sa.REAL(), nullable=False),
        ),
    ]


def upgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    for table in tables():
        if table.name not in existing:
            table.create(op.get_bind())
            continue
        # A database from before Alembic: rebuild the table, keeping its rows. Its inline
        # "REFERENCES ... ON DELETE CASCADE" is not seen by reflection, so a later batch
        # migration would otherwise drop the cascade without saying so.
        with op.batch_alter_table(table.name, copy_from=table, recreate="always"):
            pass


def downgrade() -> None:
    raise NotImplementedError("Downgrading below 0001 would delete the library")
