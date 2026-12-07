"""Add articles.model_lean / model_lean_reason / model_lean_at.

Revision ID: b4e7a1c9d2f5
Revises: e3b9d4a7c1f8
Create Date: 2026-12-06

"Rate bias" stores the model's reading of one article here instead of
overwriting articles.bias_score (the outlet's rating). Nullable columns only.
"""
from alembic import op
import sqlalchemy as sa

revision = 'b4e7a1c9d2f5'
down_revision = 'e3b9d4a7c1f8'
branch_labels = None
depends_on = None

_COLUMNS = (
    ("model_lean", sa.SmallInteger()),
    ("model_lean_reason", sa.Text()),
    ("model_lean_at", sa.DateTime()),
)


def upgrade():
    have = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("articles")}
    for name, type_ in _COLUMNS:
        if name not in have:
            op.add_column("articles", sa.Column(name, type_, nullable=True))


def downgrade():
    for name, _ in reversed(_COLUMNS):
        op.drop_column("articles", name)
