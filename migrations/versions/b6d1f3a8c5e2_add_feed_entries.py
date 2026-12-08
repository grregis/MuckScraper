"""Add feed_entries: RSS headlines stored before they are scraped, for
Breaking News.

Revision ID: b6d1f3a8c5e2
Revises: b4e7a1c9d2f5
Create Date: 2026-12-06

Nothing reads or fills it until Breaking News is switched on in Settings.
"""
from alembic import op
import sqlalchemy as sa

revision = 'b6d1f3a8c5e2'
down_revision = 'b4e7a1c9d2f5'
branch_labels = None
depends_on = None

_NOW = sa.text("(now() at time zone 'utc')")


def upgrade():
    # create_app() runs db.create_all(), so the table can already exist.
    if "feed_entries" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "feed_entries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("url", sa.String(length=2000), nullable=False, unique=True),
        sa.Column("link", sa.String(length=2000), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("source_name", sa.String(length=200), nullable=False),
        sa.Column("feed_url", sa.String(length=2000), nullable=True),
        sa.Column("image_url", sa.String(length=2000), nullable=True),
        sa.Column("published_at", sa.DateTime(), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False, server_default=_NOW),
        sa.Column("outlet_count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("is_breaking", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("cluster_id", sa.Integer(), nullable=True),
    )
    op.create_index("ix_feed_entries_published_at", "feed_entries", ["published_at"])
    op.create_index("ix_feed_entries_breaking", "feed_entries", ["is_breaking", "published_at"])


def downgrade():
    op.drop_index("ix_feed_entries_breaking", table_name="feed_entries")
    op.drop_index("ix_feed_entries_published_at", table_name="feed_entries")
    op.drop_table("feed_entries")
