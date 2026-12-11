"""Account for terminal delivery failures removed with recovered episodes."""

from alembic import op

revision = "0010_terminal_retention"
down_revision = "0009_channel_pause"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE retention_delivery_totals (
            gateway_id TEXT NOT NULL REFERENCES gateways(gateway_id),
            category TEXT NOT NULL,
            channel TEXT NOT NULL CHECK (channel IN ('telegram','email')),
            permanent_failures INTEGER NOT NULL CHECK (permanent_failures >= 0),
            terminal_unknown INTEGER NOT NULL CHECK (terminal_unknown >= 0),
            PRIMARY KEY(gateway_id,category,channel)
        ) WITHOUT ROWID
    """)


def downgrade() -> None:
    raise RuntimeError("destructive downgrade is not supported; restore verified backup")
