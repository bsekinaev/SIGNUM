"""Persistent reachability, component evidence and bounded transition journal."""

from alembic import op

revision = "0002_monitoring"
down_revision = "0001_admission"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE reachability (
            gateway_id TEXT PRIMARY KEY REFERENCES gateways(gateway_id) ON DELETE CASCADE,
            epoch TEXT NOT NULL,
            expected_since_ms INTEGER NOT NULL CHECK (expected_since_ms >= 0),
            state TEXT NOT NULL CHECK (state IN ('INIT','ONLINE','SUSPECT','LOST','RECOVERING')),
            boot_id TEXT,
            outage_id TEXT,
            recovery_count INTEGER NOT NULL DEFAULT 0 CHECK (recovery_count IN (0,1)),
            gap_count INTEGER NOT NULL DEFAULT 0,
            previous_epoch TEXT,
            sample_count INTEGER NOT NULL DEFAULT 0 CHECK (sample_count >= 0),
            evidence_saturated INTEGER NOT NULL DEFAULT 0 CHECK (evidence_saturated IN (0,1))
        )
    """)
    op.execute("""
        CREATE TABLE sample_identities (
            gateway_id TEXT NOT NULL REFERENCES gateways(gateway_id) ON DELETE CASCADE,
            component TEXT NOT NULL,
            sample_id TEXT NOT NULL,
            boot_id TEXT NOT NULL,
            epoch TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('OK','DOWN','DEGRADED','DISABLED')),
            expires_ms INTEGER NOT NULL,
            PRIMARY KEY(gateway_id,component,sample_id)
        ) WITHOUT ROWID
    """)
    op.execute("""
        CREATE TABLE component_evidence (
            gateway_id TEXT NOT NULL REFERENCES gateways(gateway_id) ON DELETE CASCADE,
            component TEXT NOT NULL,
            status TEXT NOT NULL CHECK (
                status IN ('OK','DOWN','DEGRADED','DISABLED','UNKNOWN','STALE')
            ),
            sample_id TEXT,
            expires_ms INTEGER,
            PRIMARY KEY(gateway_id,component),
            CHECK ((sample_id IS NULL) = (expires_ms IS NULL))
        ) WITHOUT ROWID
    """)
    op.execute("""
        CREATE TABLE reachability_events (
            event_id INTEGER PRIMARY KEY,
            gateway_id TEXT NOT NULL REFERENCES gateways(gateway_id) ON DELETE CASCADE,
            outage_id TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('LOST','RECOVERED')),
            epoch TEXT NOT NULL,
            observed_ms INTEGER NOT NULL,
            UNIQUE(gateway_id,outage_id,kind)
        )
    """)
    op.execute("""
        CREATE INDEX reachability_events_gateway ON reachability_events(gateway_id,event_id)
    """)


def downgrade() -> None:
    raise RuntimeError("destructive downgrade is not supported; restore verified backup")
