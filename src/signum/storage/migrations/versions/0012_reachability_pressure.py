"""Bounded current-outage reserve and coverage loss accounting."""

from alembic import op

revision = "0012_reachability_pressure"
down_revision = "0011_component_pressure"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE reachability_pressure (
            gateway_id TEXT PRIMARY KEY REFERENCES gateways(gateway_id),
            deferred_opens INTEGER NOT NULL CHECK (deferred_opens > 0),
            promoted_opens INTEGER NOT NULL CHECK (promoted_opens >= 0),
            unrecorded_recoveries INTEGER NOT NULL CHECK (unrecorded_recoveries >= 0),
            outage_id TEXT,
            opened_epoch TEXT,
            opened_ms INTEGER CHECK (opened_ms >= 0),
            retry_epoch TEXT,
            retry_ms INTEGER CHECK (retry_ms >= 0),
            CHECK ((outage_id IS NULL AND opened_epoch IS NULL AND opened_ms IS NULL
                AND retry_epoch IS NULL AND retry_ms IS NULL)
                OR (outage_id IS NOT NULL AND opened_epoch IS NOT NULL AND opened_ms IS NOT NULL
                    AND retry_epoch IS NOT NULL AND retry_ms IS NOT NULL)),
            CHECK (deferred_opens = promoted_opens + unrecorded_recoveries
                + CASE WHEN outage_id IS NULL THEN 0 ELSE 1 END)
        ) WITHOUT ROWID
    """)


def downgrade() -> None:
    raise RuntimeError("destructive downgrade is not supported; restore verified backup")
