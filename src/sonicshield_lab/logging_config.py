"""Structured logging setup for SonicShield Lab."""

from __future__ import annotations

import logging
import sys

PACKAGE_LOGGER_NAME = "sonicshield_lab"


def get_logger(name: str) -> logging.Logger:
    """Return a child logger within the ``sonicshield_lab`` namespace."""
    return logging.getLogger(name)


def configure_logging(*, verbose: bool = False, stream: object | None = None) -> logging.Logger:
    """Configure root package logger with structured level/source formatting.

    By default only warnings and errors are emitted to ``stderr`` so terminal TUI/HUD
    screens remain clean; pass ``verbose=True`` (or CLI ``--verbose``) for debug logs.
    """
    logger = logging.getLogger(PACKAGE_LOGGER_NAME)
    level = logging.DEBUG if verbose else logging.WARNING
    logger.setLevel(level)

    target_stream = sys.stderr if stream is None else stream
    formatter = logging.Formatter(
        fmt="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        datefmt="%H:%M:%S",
    )

    if not logger.handlers:
        new_handler = logging.StreamHandler(target_stream)  # type: ignore[arg-type]
        new_handler.setFormatter(formatter)
        new_handler.setLevel(level)
        logger.addHandler(new_handler)
    else:
        for existing in logger.handlers:
            existing.setLevel(level)
            existing.setFormatter(formatter)

    logger.propagate = False
    return logger
