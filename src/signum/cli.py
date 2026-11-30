import argparse
from collections.abc import Sequence

import uvicorn

from signum.api import create_app


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="signum")
    parser.add_argument("--version", action="version", version="0.1.0.dev0")
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("serve", help="Start a local development API")
    subcommands.add_parser("check-config", help="Validate local application configuration")
    args = parser.parse_args(argv)
    app = create_app()
    if args.command == "serve":
        uvicorn.run(app, host="127.0.0.1", port=8000, access_log=False)
    return 0
