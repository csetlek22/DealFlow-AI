"""Evidence repository (typed claims; classes never merged).

Evidence is the knowledge graph's "attributed claim" node: each row carries a
``class``, ``source``, ``confidence``, and ``extraction_method``. The service
layer enforces canonical values via ``domain.evidence``; this repository only
persists. Idempotency is check-then-insert on ``(prospect_id, class, source,
claim)`` so re-running analysis on the same message does not duplicate a claim.
"""

import sqlite3

from storage.ids import new_ulid, now_iso

_COLUMNS = (
    "id, prospect_id, class, claim, source, confidence, extraction_method, "
    "supports_hypothesis, category, created_at"
)


def find_existing(conn, prospect_id, cls, source, claim):
    """Return the evidence row already recorded for the same claim, or ``None``."""
    return conn.execute(
        f"SELECT {_COLUMNS} FROM evidence "
        "WHERE prospect_id = ? AND class = ? AND source = ? AND claim = ?",
        (prospect_id, cls, source, claim),
    ).fetchone()


def insert_evidence(
    conn,
    *,
    prospect_id,
    cls,
    claim,
    source,
    confidence,
    extraction_method,
    supports_hypothesis=None,
    category=None,
    now=None,
):
    """Insert an evidence row and return ``{"id", "created"}``.

    Idempotent on ``(prospect_id, class, source, claim)``: an existing identical
    claim is returned unchanged instead of a duplicate row. ``category`` is an
    orthogonal bucketing (``None`` = unknown/not categorized); it is not part of
    the idempotency key, so re-analysis of an already-persisted claim does not
    duplicate it.
    """
    existing = find_existing(conn, prospect_id, cls, source, claim)
    if existing is not None:
        return {"id": existing["id"], "created": False}

    evidence_id = new_ulid()
    ts = now or now_iso()
    try:
        conn.execute(
            "INSERT INTO evidence "
            "(id, prospect_id, class, claim, source, confidence, "
            " extraction_method, supports_hypothesis, category, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                evidence_id,
                prospect_id,
                cls,
                claim,
                source,
                confidence,
                extraction_method,
                supports_hypothesis,
                category,
                ts,
            ),
        )
    except sqlite3.IntegrityError:
        # A concurrent connection inserted the same claim first; return it.
        existing = find_existing(conn, prospect_id, cls, source, claim)
        if existing is not None:
            return {"id": existing["id"], "created": False}
        raise
    return {"id": evidence_id, "created": True}


def list_evidence(conn, prospect_id):
    """Return a prospect's evidence rows ordered by creation time."""
    return conn.execute(
        f"SELECT {_COLUMNS} FROM evidence WHERE prospect_id = ? "
        "ORDER BY created_at ASC, id ASC",
        (prospect_id,),
    ).fetchall()
