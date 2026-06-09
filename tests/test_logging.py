"""Test logging setup writes structured records to file."""

from __future__ import annotations

import importlib
import json
import os


def test_setup_logging_writes_json_file(tmp_path, monkeypatch):
    import utils.logging as logmod
    importlib.reload(logmod)  # reset _CONFIGURED

    log_file = tmp_path / "mcp.log"
    logmod.setup_logging(level="INFO", log_file=str(log_file))

    import structlog
    log = structlog.get_logger("test.logging")
    log.info("event_one", k="v", n=7)

    assert log_file.exists()
    lines = log_file.read_text().strip().splitlines()
    rec = json.loads(lines[0])
    assert rec["event"] == "event_one"
    assert rec["k"] == "v" and rec["n"] == 7
    assert "timestamp" in rec and "level" in rec


def test_setup_logging_idempotent(tmp_path):
    import utils.logging as logmod
    importlib.reload(logmod)
    f = tmp_path / "a.log"
    logmod.setup_logging(level="INFO", log_file=str(f))
    # second call is a no-op (already configured)
    logmod.setup_logging(level="DEBUG", log_file=str(f))
    assert logmod._CONFIGURED is True
