"""Index articles.author for the Journalists list and the byline filter

The Search page's Journalists tab groups articles by byline, and the Articles
tab filters on one exact byline. Additive: an index only.

Revision ID: d5a9c3e1b7f2
Revises: b6d1f3a8c5e2
Create Date: 2026-12-10
"""
from alembic import op


revision = 'd5a9c3e1b7f2'
down_revision = 'b6d1f3a8c5e2'
branch_labels = None
depends_on = None


def upgrade():
    op.create_index('ix_articles_author', 'articles', ['author'], unique=False, if_not_exists=True)


def downgrade():
    op.drop_index('ix_articles_author', table_name='articles', if_exists=True)
