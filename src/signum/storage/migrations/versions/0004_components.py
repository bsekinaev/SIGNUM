"""Bounded component incident debounce and source observation watermarks."""

from alembic import op

revision = "0004_components"
down_revision = "0003_incidents"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE component_streaks (
            gateway_id TEXT NOT NULL REFERENCES gateways(gateway_id),
            category TEXT NOT NULL,
            direction TEXT NOT NULL CHECK (direction IN ('FAIL','OK')),
            count INTEGER NOT NULL CHECK (count BETWEEN 1 AND 3),
            expires_ms INTEGER NOT NULL,
            PRIMARY KEY(gateway_id,category)
        ) WITHOUT ROWID
    """)
    op.execute("""
        CREATE TABLE component_watermarks (
            gateway_id TEXT NOT NULL REFERENCES gateways(gateway_id),
            component TEXT NOT NULL,
            boot_id TEXT NOT NULL,
            checked_uptime INTEGER NOT NULL CHECK (checked_uptime >= 0),
            sample_id TEXT NOT NULL,
            PRIMARY KEY(gateway_id,component)
        ) WITHOUT ROWID
    """)


def downgrade() -> None:
    raise RuntimeError("destructive downgrade is not supported; restore verified backup")
