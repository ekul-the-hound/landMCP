#!/usr/bin/env python3
"""HTTP entry point for the real-estate-mcp server (for ChatGPT / remote clients).

This runs the same FastMCP server you use over stdio, exposed over streamable
HTTP with NO authentication. ChatGPT's custom-connector UI only offers "No Auth"
or full "OAuth" - and OAuth is far too heavy for local testing - so this server
is intentionally open. Protect it by keeping the Cloudflare quick-tunnel URL
private and shutting the tunnel down when you're done.

    # 1. (optional) choose host/port
    $env:MCP_HOST = "127.0.0.1"      # default 127.0.0.1
    $env:MCP_PORT = "8000"           # default 8000

    # 2. run this instead of run_server.py
    python run_http_server.py

    # 3. in another window, tunnel to the same port
    cloudflared tunnel --url http://localhost:8000

The MCP endpoint is served at the tunnel URL + "/mcp", e.g.
    https://<random>.trycloudflare.com/mcp

SECURITY NOTE: anyone with the tunnel URL can call these tools while the tunnel
is live. That's acceptable for a short test (the URL is random and unlisted),
but do not leave this running unattended, and never point it at anything
sensitive. When you're done testing, stop the tunnel (Ctrl+C in that window).
"""

from __future__ import annotations

import os
import sys

from dotenv import load_dotenv


def _build_app():
    """Build the Starlette HTTP app for the MCP server.

    Imported lazily (after .env is loaded) so settings read at import time pick
    up environment variables. Backend services are initialized on startup and
    torn down on shutdown, chained onto the MCP app's own lifespan.
    """
    from contextlib import asynccontextmanager

    from servers.mcp_server import _services, mcp

    # http_app() mounts the MCP handler at the given path and returns a
    # Starlette app. No middleware = no auth.
    #
    # stateless_http=True + json_response=True is what makes this work
    # reliably through a Cloudflare quick tunnel with ChatGPT. In the default
    # (stateful) mode the server keeps a per-session SSE stream open, and that
    # long-lived stream gets torn down through the tunnel ("stream canceled by
    # remote") causing connect/retry loops. Stateless mode treats each request
    # as self-contained and replies with a single JSON response instead of a
    # persistent event stream, which tunnels cleanly.
    app = mcp.http_app(
        path="/mcp",
        stateless_http=True,
        json_response=True,
    )

    existing_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app_):
        await _services.init()
        try:
            if existing_lifespan is not None:
                async with existing_lifespan(app_):
                    yield
            else:
                yield
        finally:
            await _services.shutdown()

    app.router.lifespan_context = lifespan
    return app


def main() -> None:
    load_dotenv()

    host = os.getenv("MCP_HOST", "127.0.0.1")
    port = int(os.getenv("MCP_PORT", "8000"))

    from servers.mcp_server import setup_logging

    setup_logging()

    import uvicorn

    app = _build_app()
    print(
        f"real-estate-mcp (HTTP) on http://{host}:{port}/mcp  (NO auth)",
        file=sys.stderr,
    )
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nShutting down.", file=sys.stderr)
        sys.exit(0)