"""Structured JSON logs (plan C017): job ids, stages, counts and timings.

Source text, questions, answers, tokens and passwords are never logged.
"""

from __future__ import annotations

import json
import logging
import sys
import time

_logger = logging.getLogger("codeatlas")
_BANNED = {"text", "excerpt", "content", "body", "question", "password", "token", "secret"}


def configure(level: str = "INFO") -> None:
    if _logger.handlers:
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(message)s"))
    _logger.addHandler(handler)
    _logger.setLevel(level.upper())
    _logger.propagate = False


def log(event: str, level: int = logging.INFO, **fields) -> dict:
    record = {"ts": round(time.time(), 3), "event": event}
    record.update({k: v for k, v in fields.items() if k not in _BANNED})
    _logger.log(level, json.dumps(record, default=str, sort_keys=True))
    return record
