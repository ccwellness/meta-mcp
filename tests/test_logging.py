"""Tests that logging is configured to stderr (keeping stdout a clean JSON-RPC channel)."""

from __future__ import annotations

import sys

import structlog

from meta_ads.logging import configure_stderr_logging


def test_configure_stderr_logging_targets_stderr() -> None:
    configure_stderr_logging()
    logger = structlog.get_logger("test")
    # The configured logger factory writes to stderr, not stdout.
    bound = logger.bind()
    assert bound._logger.__dict__.get("_file", sys.stderr) is sys.stderr
