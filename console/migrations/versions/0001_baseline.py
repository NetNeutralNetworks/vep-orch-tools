"""Baseline: the schema as tools/db_upgrade.py creates it on an empty database.

Nothing to do here; later schema changes are migrations that follow this one.

Revision ID: 0001_baseline
Revises:
"""

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
