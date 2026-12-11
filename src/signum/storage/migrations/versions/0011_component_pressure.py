"""Bounded accounting for component transitions deferred by a full backlog."""

from alembic import op

revision = "0011_component_pressure"
down_revision = "0010_terminal_retention"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE component_pressure (
            gateway_id TEXT NOT NULL REFERENCES gateways(gateway_id),
            category TEXT NOT NULL CHECK (category IN (
                'WAN_DOWN','MAIN_VPN_DOWN','TORRENT_VPN_DOWN','DNS_DOWN',
                'HEALTH_CORE_DOWN','BOTH_VPN_DOWN'
            )),
            deferred_count INTEGER NOT NULL CHECK (deferred_count > 0),
            last_epoch TEXT NOT NULL,
            last_ms INTEGER NOT NULL CHECK (last_ms >= 0),
            PRIMARY KEY(gateway_id,category)
        ) WITHOUT ROWID
    """)


def downgrade() -> None:
    raise RuntimeError("destructive downgrade is not supported; restore verified backup")
