"""Daily-run record repository (one row per run; spec #17 US3)."""

from storage.ids import new_ulid, now_iso

_COLUMNS = (
    "id, started_at, ended_at, status, phase, stop_reason, "
    "read_count, write_count, unmatched_count"
)


def create(conn, *, phase, status="running", now=None):
    """Insert a fresh ``running`` run record and return it."""
    run_id = new_ulid()
    ts = now or now_iso()
    conn.execute(
        "INSERT INTO daily_runs "
        "(id, started_at, status, phase, read_count, write_count, "
        " unmatched_count) "
        "VALUES (?, ?, ?, ?, 0, 0, 0)",
        (run_id, ts, status, phase),
    )
    return get_run(conn, run_id)


def finish(
    conn,
    run_id,
    *,
    status,
    phase,
    stop_reason=None,
    read_count=0,
    write_count=0,
    unmatched_count=0,
    now=None,
):
    """Stamp the run's end state (status, phase, reason, counts) and return it."""
    conn.execute(
        "UPDATE daily_runs "
        "SET ended_at = ?, status = ?, phase = ?, stop_reason = ?, "
        "    read_count = ?, write_count = ?, unmatched_count = ? "
        "WHERE id = ?",
        (
            now or now_iso(),
            status,
            phase,
            stop_reason,
            read_count,
            write_count,
            unmatched_count,
            run_id,
        ),
    )
    return get_run(conn, run_id)


def get_run(conn, run_id):
    """Return a run record by id, or ``None``."""
    return conn.execute(
        f"SELECT {_COLUMNS} FROM daily_runs WHERE id = ?", (run_id,)
    ).fetchone()


def list_runs(conn):
    """Return all run records newest first."""
    return conn.execute(
        f"SELECT {_COLUMNS} FROM daily_runs "
        "ORDER BY started_at DESC, id DESC"
    ).fetchall()


def list_other_runs(conn, *, before_run_id):
    """Return every run except ``before_run_id``, newest first.

    The interruption sweep's input: prior run records a fresh manual run
    must inspect (and finalize if a dead process left them stuck).
    """
    return conn.execute(
        "SELECT id, status, phase, stop_reason FROM daily_runs "
        "WHERE id != ? ORDER BY started_at DESC, id DESC",
        (before_run_id,),
    ).fetchall()
