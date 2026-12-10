"""feed_entries: description, author and ingested_at, for catch-up

Busy feeds list only their last hour or two of stories (the New York Post's
25 entries cover about 40 minutes), so a run every few hours misses most of
them. With catch-up on, the headline poller keeps each entry's description
and byline, and every run ingests the entries that aren't articles yet
(news_fetcher/feed_catchup.py). Additive: three nullable columns and an index.

Revision ID: e8c4a2f6d1b9
Revises: d5a9c3e1b7f2
Create Date: 2026-12-10
"""
from alembic import op
import sqlalchemy as sa


revision = 'e8c4a2f6d1b9'
down_revision = 'd5a9c3e1b7f2'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('feed_entries', sa.Column('description', sa.Text(), nullable=True))
    op.add_column('feed_entries', sa.Column('author', sa.String(length=300), nullable=True))
    op.add_column('feed_entries', sa.Column('ingested_at', sa.DateTime(), nullable=True))
    op.create_index('ix_feed_entries_ingest', 'feed_entries', ['ingested_at', 'first_seen_at'], unique=False)


def downgrade():
    op.drop_index('ix_feed_entries_ingest', table_name='feed_entries')
    op.drop_column('feed_entries', 'ingested_at')
    op.drop_column('feed_entries', 'author')
    op.drop_column('feed_entries', 'description')
