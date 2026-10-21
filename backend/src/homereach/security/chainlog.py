"""An append-only log whose records are hash-chained: each record carries the hash of the one before it, so an entry that is
edited, removed from the middle, or reordered shows up when the chain is checked. Used for the claim issuance log (ID-3) and the
model signing log (GOV-7).

What it does not do: a log held by whoever it records cannot prove its own tail was not cut off. Copy it to storage that party
cannot rewrite and check the copy. Records name what was done and by whom, never key material or signatures."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path


class ChainLogError(Exception):
    """The log does not chain, or a record could not be written."""


def _digest(body: dict) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _last(path: Path) -> tuple[int, str]:
    if not path.exists():
        return 0, ""
    last = None
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                last = line
    if last is None:
        return 0, ""
    try:
        rec = json.loads(last)
        return int(rec["seq"]), str(rec["hash"])
    except (ValueError, KeyError, TypeError):
        raise ChainLogError("the last log line is not a log record") from None


def append(path: str | Path, fields: dict) -> dict:
    """Add one record and flush it to disk before returning. `fields` must not use the keys seq, prev or hash."""
    path = Path(path)
    if {"seq", "prev", "hash"} & set(fields):
        raise ChainLogError("seq, prev and hash are reserved")
    seq, prev = _last(path)
    body = {**fields, "seq": seq + 1, "prev": prev}
    rec = {**body, "hash": _digest(body)}
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, sort_keys=True) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return rec


def read(path: str | Path) -> list[dict]:
    """The records, in order, after checking the whole chain. Raises ChainLogError naming the first record that does not chain."""
    prev, out = "", []
    for n, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
            claimed = rec.pop("hash")
        except (ValueError, KeyError, AttributeError):
            raise ChainLogError(f"line {n}: not a log record") from None
        count = len(out) + 1
        if not isinstance(rec, dict) or rec.get("seq") != count or rec.get("prev") != prev or _digest(rec) != claimed:
            raise ChainLogError(f"record {count} (line {n}) does not chain: the log was changed, reordered or truncated before it")
        out.append(rec)
        prev = claimed
    return out


def verify(path: str | Path) -> int:
    """Number of records, or raises ChainLogError naming the first record that does not chain."""
    return len(read(path))