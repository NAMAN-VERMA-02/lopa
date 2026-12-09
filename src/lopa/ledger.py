"""Append-only, hash-chained evidence of every erasure.

Each line is one JSON entry. Its `hash` covers the entry and the previous
entry's hash, so editing or deleting any past line breaks the chain from that
point on. Entries never hold the subject's identifiers: only an HMAC of them,
so whoever holds the key can later show which request an entry answers.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path

GENESIS = "0" * 64


def _digest(entry: dict) -> str:
    body = {k: v for k, v in entry.items() if k != "hash"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


def load_key(path: str | Path | None = None) -> bytes:
    """The HMAC key: LOPA_KEY (hex) if set, else a key file created on first use."""
    env = os.environ.get("LOPA_KEY")
    if env:
        return bytes.fromhex(env)
    p = Path(path or os.environ.get("LOPA_KEY_FILE") or Path.home() / ".lopa" / "key")
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(secrets.token_hex(32), encoding="utf-8")
        try:
            p.chmod(0o600)
        except OSError:
            pass
    return bytes.fromhex(p.read_text(encoding="utf-8").strip())


def entries(path: str | Path) -> list[dict]:
    p = Path(path)
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def append(path: str | Path, record: dict) -> dict:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    existing = entries(p)
    prev = existing[-1]["hash"] if existing else GENESIS
    entry = {"seq": len(existing) + 1, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
             **record, "prev": prev}
    entry["hash"] = _digest(entry)
    with open(p, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, sort_keys=True, default=str) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return entry


def verify(path: str | Path) -> tuple[bool, int, str]:
    """(ok, entries checked, problem). Problem is empty when the chain is intact."""
    prev = GENESIS
    items = entries(path)
    for i, entry in enumerate(items, 1):
        if entry.get("prev") != prev:
            return False, i, f"entry {i} does not follow entry {i - 1} (a line was removed or reordered)"
        if _digest(entry) != entry.get("hash"):
            return False, i, f"entry {i} was edited after it was written"
        prev = entry["hash"]
    return True, len(items), ""
