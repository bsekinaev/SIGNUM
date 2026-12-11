import argparse
import json
from collections.abc import Sequence
from pathlib import Path

import uvicorn

from signum.api import create_app
from signum.protocol.models import ProtocolError
from signum.providers.config import configured_providers
from signum.runtime import require_database
from signum.settings import Settings
from signum.storage.backup import BackupError, backup_database
from signum.storage.delivery_diagnostics import DeliveryDiagnosticsError, delivery_snapshot
from signum.storage.engine import database_engine, migrate
from signum.storage.hold_release import release_hold
from signum.storage.owner import DatabaseOwner
from signum.storage.pressure_diagnostics import PressureDiagnosticsError, pressure_snapshot
from signum.storage.store import AdmissionStore


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="signum")
    parser.add_argument("--version", action="version", version="0.1.0.dev0")
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("serve", help="Start a local development API")
    subcommands.add_parser("check-config", help="Validate local application configuration")
    init = subcommands.add_parser("init-db", help="Offline local database migration")
    init.add_argument("path", type=Path)
    provision = subcommands.add_parser("provision", help="Offline local gateway provisioning")
    provision.add_argument("path", type=Path)
    provision.add_argument("gateway_id")
    provision.add_argument("--ordered-samples", action="store_true")
    diagnostics = subcommands.add_parser(
        "delivery-status", help="Read persisted delivery counts without activating the runtime"
    )
    diagnostics.add_argument("path", type=Path)
    backup = subcommands.add_parser("backup-db", help="Create a verified offline SQLite backup")
    backup.add_argument("source", type=Path)
    backup.add_argument("destination", type=Path)
    release = subcommands.add_parser(
        "release-channel-hold", help="Offline release of an independently cleared provider hold"
    )
    release.add_argument("path", type=Path)
    release.add_argument("channel", choices=("telegram", "email"))
    release.add_argument("--confirm-provider-cleared", action="store_true", required=True)
    pressure = subcommands.add_parser("pressure-status", help="Read persisted storage pressure")
    pressure.add_argument("path", type=Path)
    args = parser.parse_args(argv)
    if args.command == "pressure-status":
        try:
            categories = pressure_snapshot(args.path)
        except PressureDiagnosticsError:
            parser.exit(1, "pressure diagnostics unavailable\n")
        print(
            json.dumps(
                {"schema_version": 1, "scope": "storage_pressure", "categories": categories},
                sort_keys=True,
            )
        )
        return 0
    if args.command == "release-channel-hold":
        try:
            if not args.path.is_file():
                raise RuntimeError("hold release refused")
            owner = DatabaseOwner.acquire(args.path)
            try:
                engine = require_database(args.path)
                try:
                    release_hold(engine, args.channel)
                finally:
                    engine.dispose()
            finally:
                owner.close()
        except (RuntimeError, ProtocolError):
            parser.exit(1, "hold release refused\n")
        print("CHANNEL_HOLD_RELEASED")
        return 0
    if args.command == "backup-db":
        try:
            backup_database(args.source, args.destination)
        except BackupError:
            parser.exit(1, "backup unavailable; inspect destination before retrying\n")
        print("BACKUP_VERIFIED")
        return 0
    if args.command == "delivery-status":
        try:
            channels = delivery_snapshot(args.path)
        except DeliveryDiagnosticsError:
            parser.exit(1, "delivery diagnostics unavailable\n")
        print(
            json.dumps(
                {"schema_version": 1, "scope": "persisted_outbox", "channels": channels},
                sort_keys=True,
            )
        )
        return 0
    settings = Settings()
    if args.command in ("init-db", "provision"):
        if settings.environment == "production":
            parser.error("local administration disabled in production")
        owner = DatabaseOwner.acquire(args.path)
        try:
            engine = (
                database_engine(args.path)
                if args.command == "init-db"
                else require_database(args.path)
            )
            try:
                if args.command == "init-db":
                    migrate(engine)
                else:
                    print(
                        AdmissionStore.activate(engine).provision(
                            args.gateway_id, ordered_samples=args.ordered_samples
                        )
                    )
            finally:
                engine.dispose()
        finally:
            owner.close()
        return 0
    if args.command == "check-config":
        configured_providers(settings)
        return 0
    app = create_app(settings)
    if args.command == "serve":
        uvicorn.run(
            app,
            host="127.0.0.1",
            port=8000,
            access_log=False,
            workers=1,
            proxy_headers=False,
            limit_concurrency=16,
        )
    return 0
