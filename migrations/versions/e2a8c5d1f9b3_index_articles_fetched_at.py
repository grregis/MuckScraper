"""Index articles.fetched_at.

Revision ID: e2a8c5d1f9b3
Revises: c3a8e5d1b7f4
Create Date: 2026-11-30

The quality report, copy detector, opinion linker, headline generator, edition
content pass and the scrape blocklist page all select articles fetched since
some time, which scanned the whole table on every call.
"""
from alembic import op

revision = 'e2a8c5d1f9b3'
down_revision = 'c3a8e5d1b7f4'
branch_labels = None
depends_on = None


def upgrade():
    # IF NOT EXISTS: create_app() and the scheduler run db.create_all(), which
    # creates the index from the model before this migration runs on a live
    # install.
    op.execute("CREATE INDEX IF NOT EXISTS ix_articles_fetched_at ON articles (fetched_at)")


def downgrade():
    op.execute("DROP INDEX IF EXISTS ix_articles_fetched_at")
