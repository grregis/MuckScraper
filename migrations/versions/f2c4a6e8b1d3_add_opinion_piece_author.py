"""Add opinion_pieces.author: the columnist's byline.

Revision ID: f2c4a6e8b1d3
Revises: c3a8e5d1b7f4
Create Date: 2026-12-06

Taken from the Op/Ed feed entry's author, else from the scraped page. Adds a
nullable column only; existing rows keep NULL.
"""
from alembic import op
import sqlalchemy as sa

revision = 'f2c4a6e8b1d3'
down_revision = 'c3a8e5d1b7f4'
branch_labels = None
depends_on = None


def upgrade():
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("opinion_pieces")}
    if "author" not in columns:
        op.add_column("opinion_pieces", sa.Column("author", sa.String(), nullable=True))


def downgrade():
    op.drop_column("opinion_pieces", "author")
