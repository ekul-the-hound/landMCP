#!/usr/bin/env python3
"""Entry point for the Land.com MCP server.

Loads environment from .env, then initializes and runs the server.

    python run_server.py
"""

from __future__ import annotations

import sys

from dotenv import load_dotenv


def main() -> None:
    # Load .env before importing modules that read settings at import time.
    load_dotenv()

    # Imported here so .env is already loaded.
    from servers.mcp_server import main as server_main

    server_main()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nShutting down.", file=sys.stderr)
        sys.exit(0)
