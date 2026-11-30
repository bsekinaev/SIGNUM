"""Initial durable registry and active session state."""

from alembic import op

revision = "0001_admission"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE admission_epoch (
            singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
            epoch TEXT NOT NULL,
            clock_ms INTEGER NOT NULL CHECK (clock_ms >= 0)
        )
    """)
    op.execute("""
        CREATE TABLE gateways (
            gateway_id TEXT PRIMARY KEY,
            credential_digest BLOB NOT NULL CHECK (length(credential_digest) = 32),
            generation INTEGER NOT NULL CHECK (generation >= 1),
            enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
            last_seen_epoch TEXT,
            last_seen_ms INTEGER,
            CHECK ((last_seen_epoch IS NULL) = (last_seen_ms IS NULL))
        )
    """)
    op.execute("""
        CREATE TABLE sessions (
            gateway_id TEXT PRIMARY KEY REFERENCES gateways(gateway_id) ON DELETE CASCADE,
            boot_id TEXT NOT NULL,
            session_id TEXT NOT NULL UNIQUE,
            epoch TEXT NOT NULL,
            credential_generation INTEGER NOT NULL,
            expires_ms INTEGER NOT NULL,
            transition_ms INTEGER NOT NULL,
            last_sequence INTEGER NOT NULL CHECK (last_sequence >= 0),
            last_digest BLOB,
            last_uptime INTEGER,
            challenge_nonce TEXT,
            challenge_sequence INTEGER,
            challenge_issued_ms INTEGER,
            challenge_expires_ms INTEGER,
            CHECK ((last_sequence = 0 AND last_digest IS NULL AND last_uptime IS NULL)
                OR (last_sequence > 0 AND length(last_digest) = 32 AND last_uptime IS NOT NULL)),
            CHECK ((challenge_nonce IS NULL AND challenge_sequence IS NULL
                AND challenge_issued_ms IS NULL AND challenge_expires_ms IS NULL)
                OR (challenge_nonce IS NOT NULL AND challenge_sequence = last_sequence + 1
                AND challenge_issued_ms IS NOT NULL AND challenge_expires_ms IS NOT NULL))
        )
    """)


def downgrade() -> None:
    raise RuntimeError("destructive downgrade is not supported; restore verified backup")
