"""Forward-only SQLite migration runner (stdlib ``sqlite3`` only).

See ``docs/architecture/MIGRATIONS.md`` for the algorithm. Each numbered
``NNNN_description.sql`` file under the migrations directory is applied exactly
once, in ascending order, inside a transaction. A migration either fully applies
*and* records its version, or applies nothing.
"""

import re
from datetime import datetime, timezone
from pathlib import Path

from storage.ids import now_iso

# A migration file containing this line rebuilds a table with ``PRAGMA
# foreign_keys`` off (outside the transaction), then verifies the rebuild with
# ``PRAGMA foreign_key_check`` before the migration is committed.
_NO_FOREIGN_KEYS_MARKER = "-- no-foreign-keys"

_MIGRATION_RE = re.compile(r"^(\d+)(?:[_-].*)?\.sql$")


class MigrationError(RuntimeError):
    """Raised when a migration cannot be applied safely."""


def _discover(migrations_dir):
    """Return ``[(version, path), ...]`` sorted ascending, validating filenames."""
    migrations_dir = Path(migrations_dir)
    entries = []
    for path in migrations_dir.glob("*.sql"):
        match = _MIGRATION_RE.match(path.name)
        if not match:
            raise MigrationError(f"Unrecognized migration filename: {path.name}")
        version = int(match.group(1))
        if version < 1:
            raise MigrationError(f"Migration version must be positive: {path.name}")
        entries.append((version, path))

    entries.sort(key=lambda entry: entry[0])

    seen = set()
    expected = 1
    for version, path in entries:
        if version in seen:
            raise MigrationError(f"Duplicate migration version {version}: {path.name}")
        seen.add(version)
        if version != expected:
            raise MigrationError(
                f"Migration version gap: expected {expected}, found {version} ({path.name})"
            )
        expected += 1

    return entries


def _split_statements(sql):
    """Split a migration file into individual SQL statements.

    Each statement is kept inside the caller's transaction (``executescript``
    would commit, defeating atomicity). Semicolons inside ``--``/``/* */``
    comments and single/double-quoted strings are not treated as separators.
    """
    statements = []
    buf = []
    i = 0
    n = len(sql)

    in_single = False
    in_double = False
    in_line_comment = False
    in_block_comment = False

    # ``CREATE TRIGGER ... BEGIN ... END`` bodies contain internal semicolons
    # that must stay inside the trigger statement rather than splitting it.
    statement_has_create = False
    statement_is_trigger = False
    in_trigger_body = False
    current_word = ""
    last_word = ""

    def _flush_word():
        nonlocal current_word, last_word
        nonlocal statement_has_create, statement_is_trigger, in_trigger_body
        if not current_word:
            return
        word = current_word.upper()
        if word == "CREATE":
            statement_has_create = True
        elif word == "TRIGGER" and statement_has_create:
            statement_is_trigger = True
        elif word == "BEGIN" and statement_is_trigger:
            in_trigger_body = True
        last_word = word
        current_word = ""

    while i < n:
        c = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""

        if in_line_comment:
            buf.append(c)
            if c == "\n":
                in_line_comment = False
            i += 1
            continue

        if in_block_comment:
            buf.append(c)
            if c == "*" and nxt == "/":
                buf.append(nxt)
                in_block_comment = False
                i += 2
                continue
            i += 1
            continue

        if in_single:
            buf.append(c)
            if c == "'" and nxt == "'":
                buf.append(nxt)
                i += 2
                continue
            if c == "'":
                in_single = False
            i += 1
            continue

        if in_double:
            buf.append(c)
            if c == '"' and nxt == '"':
                buf.append(nxt)
                i += 2
                continue
            if c == '"':
                in_double = False
            i += 1
            continue

        if c == "-" and nxt == "-":
            in_line_comment = True
            buf.append(c)
            buf.append(nxt)
            i += 2
            continue

        if c == "/" and nxt == "*":
            in_block_comment = True
            buf.append(c)
            buf.append(nxt)
            i += 2
            continue

        if c == "'":
            in_single = True
            buf.append(c)
            i += 1
            continue

        if c == '"':
            in_double = True
            buf.append(c)
            i += 1
            continue

        if c == ";":
            _flush_word()
            if in_trigger_body and last_word != "END":
                buf.append(c)
                i += 1
                continue
            statement = "".join(buf).strip()
            if statement:
                statements.append(statement)
            buf = []
            statement_has_create = False
            statement_is_trigger = False
            in_trigger_body = False
            last_word = ""
            i += 1
            continue

        if c.isalnum() or c == "_":
            current_word += c
        else:
            _flush_word()
        buf.append(c)
        i += 1

    tail = "".join(buf).strip()
    if tail:
        statements.append(tail)

    return statements


def _backup(conn, backup_dir):
    """Copy the current database to a sibling file via ``VACUUM INTO``.

    The destination path is timestamp-derived (never user input), so embedding
    it as a SQL string literal is safe; single quotes are still escaped to keep
    the literal well-formed. Called before any transaction is opened, so it
    captures a consistent snapshot.
    """
    backup_dir = Path(backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    dest = backup_dir / f"dealflow-{stamp}.db"
    # Coarse-resolution clocks (notably Windows) can return the same timestamp
    # for back-to-back migrations, so disambiguate on a collision rather than
    # overwriting or failing with "output file already exists".
    seq = 1
    while dest.exists():
        dest = backup_dir / f"dealflow-{stamp}-{seq}.db"
        seq += 1
    quoted = str(dest).replace("'", "''")
    conn.execute(f"VACUUM INTO '{quoted}'")
    return dest


def apply_migrations(conn, migrations_dir, *, backup_dir=None):
    """Apply pending migrations in numeric order; return the versions applied."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    files = _discover(migrations_dir)
    max_applied = conn.execute(
        "SELECT COALESCE(MAX(version), 0) FROM schema_migrations"
    ).fetchone()[0]

    applied = []
    for version, path in files:
        if version <= max_applied:
            continue

        if backup_dir is not None:
            _backup(conn, backup_dir)

        sql = path.read_text(encoding="utf-8")
        requires_fk_off = _NO_FOREIGN_KEYS_MARKER in sql

        if requires_fk_off:
            # Connection-level PRAGMA; must be toggled outside a transaction.
            conn.execute("PRAGMA foreign_keys = OFF")

        try:
            conn.execute("BEGIN IMMEDIATE")
            for statement in _split_statements(sql):
                conn.execute(statement)

            if requires_fk_off:
                violations = conn.execute("PRAGMA foreign_key_check").fetchall()
                if violations:
                    raise MigrationError(
                        f"Migration {path.name} left foreign-key violations"
                    )

            conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (version, now_iso()),
            )
            conn.commit()
        except MigrationError:
            conn.rollback()
            raise
        except Exception as exc:
            conn.rollback()
            raise MigrationError(
                f"Migration {path.name} failed; database remains at version {max_applied}"
            ) from exc
        finally:
            if requires_fk_off:
                conn.execute("PRAGMA foreign_keys = ON")

        applied.append(version)
        max_applied = version

    return applied
