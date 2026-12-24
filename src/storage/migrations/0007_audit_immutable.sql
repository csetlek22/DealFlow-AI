-- Make ``audit_events`` append-only at the database layer.
--
-- The application has only ever inserted audit rows, but until now that was a
-- convention rather than an invariant. These triggers reject any UPDATE or
-- DELETE with ``RAISE(ABORT, ...)``, which SQLite surfaces as
-- ``sqlite3.IntegrityError``; INSERTs remain allowed.
CREATE TRIGGER audit_events_no_update
BEFORE UPDATE ON audit_events
BEGIN
  SELECT RAISE(ABORT, 'audit_events is append-only');
END;

CREATE TRIGGER audit_events_no_delete
BEFORE DELETE ON audit_events
BEGIN
  SELECT RAISE(ABORT, 'audit_events is append-only');
END;
