"""Logging helpers for the benchmark harness."""

from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional


def setup_logging(name: str, directory: Path, filename: Optional[str] = None,
                  level: int = logging.INFO) -> logging.Logger:
    directory.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(name)
    logger.setLevel(level)
    logger.propagate = False
    if logger.handlers:
        return logger

    fmt = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
    )
    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(fmt)
    logger.addHandler(stream)

    handler = RotatingFileHandler(
        directory / (filename or f"{name}.log"),
        maxBytes=20_000_000,
        backupCount=5,
        encoding="utf-8",
    )
    handler.setFormatter(fmt)
    logger.addHandler(handler)
    return logger


def logs_dir_for(results_dir: Path) -> Path:
    return Path(os.getenv("KUMO_LOGS_DIR", str(results_dir.parent / "logs")))
