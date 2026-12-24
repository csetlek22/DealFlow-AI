"""ID and timestamp helpers for the local SQLite system of record."""

import os
import time
from datetime import datetime, timezone

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def new_ulid() -> str:
    """Return a 26-character sortable ULID (48-bit ms timestamp + 80-bit random)."""
    timestamp_ms = int(time.time() * 1000)
    raw = timestamp_ms.to_bytes(6, "big") + os.urandom(10)
    value = int.from_bytes(raw, "big")
    chars = []
    for i in range(25, -1, -1):
        chars.append(_CROCKFORD[(value >> (5 * i)) & 0x1F])
    return "".join(chars)


def now_iso() -> str:
    """Return the current UTC time as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()
