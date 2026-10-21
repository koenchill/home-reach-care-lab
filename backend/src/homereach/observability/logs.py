"""Structured JSON logs with redaction (OPS-5).

One JSON object per line. Everything that reaches the line passes through `redact`: the message is pattern-scrubbed, and extra fields
are dropped to `[REDACTED]` unless the key is on the safe list. Exceptions are reduced to their type and the last frames
(file:line:function); the exception *message* is never written because messages are where identifiers end up.
"""

from __future__ import annotations

import json
import logging
import traceback
from datetime import UTC, datetime

from .redaction import redact, scrub_string

LOG_FORMATS = ("json", "text")
_STANDARD = frozenset(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime", "taskName"}
_MARK = "_homereach_json"


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        doc: dict = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": scrub_string(record.getMessage()),
        }
        extras = {k: v for k, v in record.__dict__.items() if k not in _STANDARD and not k.startswith("_")}
        doc.update(redact(extras))
        if record.exc_info and record.exc_info[0] is not None:
            frames = [f"{f.filename.rsplit('homereach', 1)[-1]}:{f.lineno}:{f.name}" for f in traceback.extract_tb(record.exc_info[2])][-6:]
            doc["exc_type"] = record.exc_info[0].__name__
            doc["frames"] = frames
        return json.dumps(doc, default=str, separators=(",", ":"))


def configure_logging(fmt: str, level: int = logging.INFO) -> None:
    """Install the JSON handler on the `homereach` logger (once). `text` leaves logging alone. The handler writes to stderr and the
    logger stops propagating, so a line is never written twice."""
    if fmt not in LOG_FORMATS:
        raise ValueError(f"log format must be one of {', '.join(LOG_FORMATS)}")
    if fmt == "text":
        return
    logger = logging.getLogger("homereach")
    if any(getattr(h, _MARK, False) for h in logger.handlers):
        return
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    setattr(handler, _MARK, True)
    logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False
