"""Durable incidents, event history and delivery intents."""

from alembic import op

revision = "0003_incidents"
down_revision = "0002_monitoring"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE incidents (
            incident_id INTEGER PRIMARY KEY,
            gateway_id TEXT NOT NULL REFERENCES gateways(gateway_id),
            category TEXT NOT NULL,
            episode_id TEXT NOT NULL,
            state TEXT NOT NULL CHECK (state IN ('OPEN','RECOVERED')),
            opened_epoch TEXT NOT NULL,
            opened_ms INTEGER NOT NULL,
            closed_epoch TEXT,
            closed_ms INTEGER,
            UNIQUE(gateway_id,category,episode_id),
            CHECK ((state='OPEN' AND closed_epoch IS NULL AND closed_ms IS NULL)
                OR (state='RECOVERED' AND closed_epoch IS NOT NULL AND closed_ms IS NOT NULL))
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX incidents_one_open ON incidents(gateway_id,category)
        WHERE state='OPEN'
    """)
    op.execute("""
        CREATE TABLE incident_events (
            event_id INTEGER PRIMARY KEY,
            incident_id INTEGER NOT NULL REFERENCES incidents(incident_id),
            kind TEXT NOT NULL CHECK (kind IN ('OPEN','RECOVERED')),
            epoch TEXT NOT NULL,
            observed_ms INTEGER NOT NULL,
            source_event_id INTEGER UNIQUE REFERENCES reachability_events(event_id),
            UNIQUE(incident_id,kind)
        )
    """)
    op.execute("""
        CREATE TABLE notification_outbox (
            outbox_id INTEGER PRIMARY KEY,
            event_id INTEGER NOT NULL REFERENCES incident_events(event_id),
            channel TEXT NOT NULL CHECK (channel IN ('telegram','email')),
            state TEXT NOT NULL CHECK (state IN ('QUEUED','COALESCED')),
            reason TEXT CHECK (reason IN ('OBSOLETE_OPEN','HISTORICAL','DISABLED_GATEWAY')),
            UNIQUE(event_id,channel),
            CHECK ((state='QUEUED' AND reason IS NULL)
                OR (state='COALESCED' AND reason IS NOT NULL))
        )
    """)
    op.execute("CREATE INDEX outbox_queue ON notification_outbox(state,channel,outbox_id)")
    # Historical closed episodes are evidence, not new live alarms.
    op.execute("""
        INSERT INTO incidents(
            gateway_id,category,episode_id,state,opened_epoch,opened_ms,closed_epoch,closed_ms
        )
        SELECT l.gateway_id,'REACHABILITY_LOST',l.outage_id,
            CASE WHEN r.event_id IS NULL THEN 'OPEN' ELSE 'RECOVERED' END,
            l.epoch,l.observed_ms,r.epoch,r.observed_ms
        FROM reachability_events l
        LEFT JOIN reachability_events r ON r.gateway_id=l.gateway_id
            AND r.outage_id=l.outage_id AND r.kind='RECOVERED'
        WHERE l.kind='LOST'
    """)
    op.execute("""
        INSERT INTO incident_events(incident_id,kind,epoch,observed_ms,source_event_id)
        SELECT i.incident_id,CASE WHEN e.kind='LOST' THEN 'OPEN' ELSE 'RECOVERED' END,
            e.epoch,e.observed_ms,e.event_id
        FROM reachability_events e JOIN incidents i ON i.gateway_id=e.gateway_id
            AND i.episode_id=e.outage_id AND i.category='REACHABILITY_LOST'
        ORDER BY e.event_id
    """)
    op.execute("""
        INSERT INTO notification_outbox(event_id,channel,state,reason)
        SELECT e.event_id,c.channel,
            CASE WHEN g.enabled=1 AND i.state='OPEN' THEN 'QUEUED' ELSE 'COALESCED' END,
            CASE WHEN i.state='RECOVERED' THEN 'HISTORICAL'
                 WHEN g.enabled=0 THEN 'DISABLED_GATEWAY' ELSE NULL END
        FROM incident_events e JOIN incidents i USING(incident_id)
        JOIN gateways g USING(gateway_id)
        CROSS JOIN (SELECT 'telegram' AS channel UNION ALL SELECT 'email') c
    """)


def downgrade() -> None:
    raise RuntimeError("destructive downgrade is not supported; restore verified backup")
