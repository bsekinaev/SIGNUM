"""Durable delivery attempts, per-channel leases and retry scheduling."""

from alembic import op

revision = "0005_delivery"
down_revision = "0004_components"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DROP INDEX outbox_queue")
    op.execute("ALTER TABLE notification_outbox RENAME TO outbox_v3")
    op.execute("""
        CREATE TABLE notification_outbox (
            outbox_id INTEGER PRIMARY KEY,
            event_id INTEGER NOT NULL REFERENCES incident_events(event_id),
            channel TEXT NOT NULL CHECK (channel IN ('telegram','email')),
            state TEXT NOT NULL CHECK (state IN (
                'QUEUED','INFLIGHT','ACCEPTED','RETRY','PERM_FAILED','COALESCED','UNKNOWN'
            )),
            reason TEXT CHECK (reason IN ('OBSOLETE_OPEN','HISTORICAL','DISABLED_GATEWAY')),
            attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count BETWEEN 0 AND 6),
            schedule_epoch TEXT,
            due_ms INTEGER,
            delay_ms INTEGER CHECK (delay_ms BETWEEN 0 AND 86400000),
            lease_token TEXT,
            lease_epoch TEXT,
            lease_until_ms INTEGER,
            UNIQUE(event_id,channel),
            CHECK ((state='COALESCED' AND reason IS NOT NULL)
                OR (state!='COALESCED' AND reason IS NULL)),
            CHECK ((state='INFLIGHT' AND lease_token IS NOT NULL AND lease_epoch IS NOT NULL
                AND lease_until_ms IS NOT NULL)
                OR (state!='INFLIGHT' AND lease_token IS NULL AND lease_epoch IS NULL
                    AND lease_until_ms IS NULL)),
            CHECK ((due_ms IS NULL AND schedule_epoch IS NULL AND delay_ms IS NULL)
                OR (due_ms IS NOT NULL AND schedule_epoch IS NOT NULL AND delay_ms IS NOT NULL
                    AND state IN ('RETRY','UNKNOWN')))
        )
    """)
    op.execute("""
        INSERT INTO notification_outbox(outbox_id,event_id,channel,state,reason)
        SELECT outbox_id,event_id,channel,state,reason FROM outbox_v3
    """)
    op.execute("DROP TABLE outbox_v3")
    op.execute("CREATE INDEX outbox_queue ON notification_outbox(channel,state,outbox_id)")
    op.execute("""
        CREATE UNIQUE INDEX one_inflight_per_channel ON notification_outbox(channel)
        WHERE state='INFLIGHT'
    """)
    op.execute("""
        CREATE TABLE delivery_attempts (
            attempt_id INTEGER PRIMARY KEY,
            outbox_id INTEGER NOT NULL REFERENCES notification_outbox(outbox_id),
            attempt_no INTEGER NOT NULL CHECK (attempt_no BETWEEN 1 AND 6),
            lease_token TEXT NOT NULL UNIQUE,
            epoch TEXT NOT NULL,
            started_ms INTEGER NOT NULL,
            finished_epoch TEXT,
            finished_ms INTEGER,
            outcome TEXT NOT NULL CHECK (outcome IN (
                'INFLIGHT','ACCEPTED','RETRY','PERM_FAILED','UNKNOWN'
            )),
            UNIQUE(outbox_id,attempt_no),
            CHECK ((outcome='INFLIGHT' AND finished_epoch IS NULL AND finished_ms IS NULL)
                OR (outcome!='INFLIGHT' AND finished_epoch IS NOT NULL AND finished_ms IS NOT NULL))
        )
    """)
    op.execute("""
        CREATE TABLE delivery_channel_pause (
            channel TEXT PRIMARY KEY CHECK (channel IN ('telegram','email')),
            epoch TEXT NOT NULL,
            until_ms INTEGER NOT NULL,
            delay_ms INTEGER NOT NULL CHECK (delay_ms BETWEEN 1 AND 86400000)
        ) WITHOUT ROWID
    """)


def downgrade() -> None:
    raise RuntimeError("destructive downgrade is not supported; restore verified backup")
