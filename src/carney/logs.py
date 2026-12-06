"""Logging setup. Secrets are typed ``SecretStr`` in configuration, so they never reach the logs."""

from __future__ import annotations

import logging

_NOISY = ("httpx", "httpcore", "urllib3", "procrastinate.worker", "yfinance", "peewee")


def setup_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
        force=True,
    )
    for name in _NOISY:
        logging.getLogger(name).setLevel(max(logging.WARNING, logging.getLevelName(level)))
