"""Explicit opt-in ordered sample profile; existing gateways remain opaque v1."""

from alembic import op

revision = "0007_ordered_samples"
down_revision = "0006_retention"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE ordered_gateways (
            gateway_id TEXT PRIMARY KEY REFERENCES gateways(gateway_id),
            boot_id TEXT,
            last_uptime INTEGER CHECK (last_uptime >= 0),
            CHECK ((boot_id IS NULL) = (last_uptime IS NULL))
        ) WITHOUT ROWID
    """)
    op.execute("""
        CREATE TABLE ordered_boots (
            gateway_id TEXT NOT NULL REFERENCES ordered_gateways(gateway_id),
            boot_id TEXT NOT NULL,
            PRIMARY KEY(gateway_id,boot_id)
        ) WITHOUT ROWID
    """)
    op.execute("""
        CREATE TABLE ordered_samples (
            gateway_id TEXT NOT NULL REFERENCES ordered_gateways(gateway_id),
            component TEXT NOT NULL CHECK (component IN (
                'wan','main','torrent','dns','health_core'
            )),
            checked_uptime INTEGER NOT NULL CHECK (checked_uptime >= 0),
            status TEXT NOT NULL CHECK (status IN ('OK','DOWN','DEGRADED','DISABLED')),
            epoch TEXT NOT NULL,
            expires_ms INTEGER NOT NULL,
            PRIMARY KEY(gateway_id,component)
        ) WITHOUT ROWID
    """)


def downgrade() -> None:
    raise RuntimeError("destructive downgrade is not supported; restore verified backup")
