"""Bounded compaction accounting for fully resolved incident history."""

from alembic import op

revision = "0006_retention"
down_revision = "0005_delivery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE retention_totals (
            gateway_id TEXT NOT NULL REFERENCES gateways(gateway_id),
            category TEXT NOT NULL,
            episodes_removed INTEGER NOT NULL CHECK (episodes_removed >= 0),
            last_epoch TEXT NOT NULL,
            last_ms INTEGER NOT NULL CHECK (last_ms >= 0),
            PRIMARY KEY(gateway_id,category)
        ) WITHOUT ROWID
    """)
    op.execute("""
        CREATE INDEX incident_history ON incidents(gateway_id,category,state,incident_id)
    """)


def downgrade() -> None:
    raise RuntimeError("destructive downgrade is not supported; restore verified backup")
