"""Structured logging setup using structlog.

Emits two streams:
* Colorized, human-readable output to the console (stderr, so stdout stays
  clean for the MCP stdio transport).
* JSON lines to ``logs/mcp.log`` for durable, machine-parseable records.

Both include an ISO timestamp, log level, and logger name (module).
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import sys

import structlog

_CONFIGURED = False
_LOG_DIR = "logs"
_LOG_FILE = os.path.join(_LOG_DIR, "mcp.log")


def setup_logging(level: str | None = None, log_file: str | None = None) -> None:
    """Configure structlog with console (color) + file (JSON) output.

    Idempotent: safe to call multiple times. Level comes from the LOG_LEVEL
    env var unless overridden by ``level``.
    """
    global _CONFIGURED
    if _CONFIGURED:
        return

    log_level = (level or os.getenv("LOG_LEVEL", "INFO")).upper()
    numeric_level = getattr(logging, log_level, logging.INFO)
    target_file = log_file or _LOG_FILE
    os.makedirs(os.path.dirname(target_file) or ".", exist_ok=True)

    # Shared processors run before the per-handler renderer.
    shared_processors = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]

    structlog.configure(
        processors=shared_processors
        + [structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.make_filtering_bound_logger(numeric_level),
        cache_logger_on_first_use=True,
    )

    # Console handler: colorized, to stderr.
    console_handler = logging.StreamHandler(stream=sys.stderr)
    console_handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=shared_processors,
            processors=[
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                structlog.dev.ConsoleRenderer(colors=True),
            ],
        )
    )

    # File handler: JSON lines, rotating.
    file_handler = logging.handlers.RotatingFileHandler(
        target_file, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=shared_processors,
            processors=[
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                structlog.processors.JSONRenderer(),
            ],
        )
    )

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(console_handler)
    root.addHandler(file_handler)
    root.setLevel(numeric_level)

    _CONFIGURED = True
