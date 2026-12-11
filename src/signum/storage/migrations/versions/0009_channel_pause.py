"""Expand channel pause horizon; NULL deadlines represent an explicit durable hold."""

from alembic import op

revision = "0009_channel_pause"
down_revision = "0008_vpn_correlation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE delivery_channel_pause RENAME TO channel_pause_previous")
    op.execute("""
        CREATE TABLE delivery_channel_pause (
            channel TEXT PRIMARY KEY CHECK (channel IN ('telegram','email')),
            epoch TEXT NOT NULL,
            until_ms INTEGER,
            delay_ms INTEGER CHECK (delay_ms BETWEEN 1 AND 2592000000),
            CHECK ((until_ms IS NULL AND delay_ms IS NULL)
                OR (until_ms IS NOT NULL AND delay_ms IS NOT NULL))
        ) WITHOUT ROWID
    """)
    op.execute("INSERT INTO delivery_channel_pause SELECT * FROM channel_pause_previous")
    op.execute("DROP TABLE channel_pause_previous")
    op.execute("""
        CREATE TABLE delivery_hold_release (
            channel TEXT PRIMARY KEY CHECK (channel IN ('telegram','email')),
            release_count INTEGER NOT NULL CHECK (release_count > 0),
            last_released_utc TEXT NOT NULL,
            last_hold_epoch TEXT NOT NULL
        ) WITHOUT ROWID
    """)


def downgrade() -> None:
    raise RuntimeError("destructive downgrade is not supported; restore verified backup")
