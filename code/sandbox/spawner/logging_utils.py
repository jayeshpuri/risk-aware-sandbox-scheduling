"""Small logging helpers shared by the spawner services."""

from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from typing import Optional


def log_dir() -> str:
    configured = os.getenv("KUMO_LOGS_DIR")
    if configured:
        return configured
    try:
        os.makedirs("/logs", exist_ok=True)
        return "/logs"
    except OSError:
        return "logs"


def setup_logging(name: str, filename: Optional[str] = None,
                  level: int = logging.INFO) -> logging.Logger:
    directory = log_dir()
    os.makedirs(directory, exist_ok=True)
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

    path = os.path.join(directory, filename or f"{name}.log")
    file_handler = RotatingFileHandler(
        path, maxBytes=20_000_000, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    logger.addHandler(file_handler)
    return logger


def setup_jsonl_logger(name: str, filename: str) -> logging.Logger:
    directory = log_dir()
    os.makedirs(directory, exist_ok=True)
    logger = logging.getLogger(name)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if logger.handlers:
        return logger
    handler = logging.FileHandler(
        os.path.join(directory, filename), encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    return logger
