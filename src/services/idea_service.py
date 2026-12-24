"""Idea + playbook service (T1): CRUD, versioning, seeding, and audit events.

Every state-changing operation writes an ``audit_events`` row in the same
transaction as the mutation (append-only). Idea/playbook writes are the T1 slice
of the DATA_MODEL "audit trail" rule; remaining entity CRUD/import audit is
tracked in issue #16.
"""

from pydantic import ValidationError as _PydanticValidationError

from schemas import PlaybookConfig
from services.seed_data import SEED_PLAYBOOKS, playbook_fields
from storage.ids import now_iso
from storage.repositories import audit as audit_repo
from storage.repositories import ideas as ideas_repo
from storage.repositories import playbooks as playbooks_repo


class PlaybookValidationError(ValueError):
    """Raised when a playbook config does not satisfy ``PlaybookConfig``."""


def _validate_config(config):
    """Coerce and validate a playbook config, raising a clear error on failure."""
    if isinstance(config, PlaybookConfig):
        return config
    try:
        return PlaybookConfig.model_validate(config)
    except _PydanticValidationError as exc:
        raise PlaybookValidationError(f"Invalid playbook config: {exc}") from exc


# --- ideas ---

def _insert_idea(conn, *, name, hypothesis, actor):
    idea_id = ideas_repo.insert_idea(conn, name=name, hypothesis=hypothesis)
    audit_repo.write_audit(
        conn,
        entity_type="idea",
        entity_id=idea_id,
        action="idea_created",
        actor=actor,
    )
    return idea_id


def create_idea(conn, *, name, hypothesis="", actor="user"):
    """Create an active idea (and its audit event); returns the idea id."""
    name = (name or "").strip()
    if not name:
        raise ValueError("Idea name is required.")
    try:
        idea_id = _insert_idea(
            conn,
            name=name,
            hypothesis=(hypothesis or "").strip(),
            actor=actor,
        )
        conn.commit()
        return idea_id
    except Exception:
        conn.rollback()
        raise


def get_idea(conn, idea_id):
    return ideas_repo.get_idea(conn, idea_id)


def list_ideas(conn, *, include_archived=False):
    return ideas_repo.list_ideas(conn, include_archived=include_archived)


def update_idea(conn, *, idea_id, name=None, hypothesis=None, actor="user"):
    """Update an idea's name/hypothesis (``None`` leaves a field unchanged)."""
    if ideas_repo.get_idea(conn, idea_id) is None:
        raise ValueError(f"Idea not found: {idea_id}")

    new_name = name
    if name is not None:
        new_name = name.strip()
        if not new_name:
            raise ValueError("Idea name is required.")
    new_hypothesis = hypothesis
    if hypothesis is not None:
        new_hypothesis = hypothesis.strip()

    try:
        updated = ideas_repo.update_idea(
            conn, idea_id, name=new_name, hypothesis=new_hypothesis
        )
        audit_repo.write_audit(
            conn,
            entity_type="idea",
            entity_id=idea_id,
            action="idea_updated",
            actor=actor,
        )
        conn.commit()
        return updated
    except Exception:
        conn.rollback()
        raise


def _set_idea_status(conn, *, idea_id, status, action, actor):
    if ideas_repo.get_idea(conn, idea_id) is None:
        raise ValueError(f"Idea not found: {idea_id}")

    archived_at = now_iso() if status == "archived" else None
    try:
        updated = ideas_repo.set_idea_status(
            conn, idea_id, status=status, archived_at=archived_at
        )
        audit_repo.write_audit(
            conn,
            entity_type="idea",
            entity_id=idea_id,
            action=action,
            actor=actor,
            metadata={"status": status},
        )
        conn.commit()
        return updated
    except Exception:
        conn.rollback()
        raise


def archive_idea(conn, *, idea_id, actor="user"):
    """Archive an idea (idempotent: re-archiving is a no-op status-wise)."""
    return _set_idea_status(
        conn, idea_id=idea_id, status="archived", action="idea_archived", actor=actor
    )


def unarchive_idea(conn, *, idea_id, actor="user"):
    """Re-activate an archived idea."""
    return _set_idea_status(
        conn, idea_id=idea_id, status="active", action="idea_unarchived", actor=actor
    )


# --- playbooks ---

def _insert_playbook(conn, *, idea_id, config, actor):
    validated = _validate_config(config)
    version = playbooks_repo.next_version(conn, idea_id)
    playbook_id = playbooks_repo.insert_playbook(
        conn,
        idea_id=idea_id,
        version=version,
        config_json=validated.model_dump_json(),
    )
    audit_repo.write_audit(
        conn,
        entity_type="playbook",
        entity_id=playbook_id,
        action="playbook_created",
        actor=actor,
        metadata={"idea_id": idea_id, "version": version},
    )
    return playbook_id, version


def create_playbook(conn, *, idea_id, config, actor="user"):
    """Validate config, append a new immutable playbook version, and audit it."""
    if ideas_repo.get_idea(conn, idea_id) is None:
        raise ValueError(f"Idea not found: {idea_id}")

    try:
        playbook_id, version = _insert_playbook(
            conn, idea_id=idea_id, config=config, actor=actor
        )
        conn.commit()
        return {"id": playbook_id, "idea_id": idea_id, "version": version}
    except Exception:
        conn.rollback()
        raise


def list_playbooks(conn, idea_id):
    return playbooks_repo.list_playbooks(conn, idea_id)


def latest_playbook(conn, idea_id):
    return playbooks_repo.latest_playbook(conn, idea_id)


def get_playbook_config(conn, idea_id):
    """Return ``(PlaybookConfig, version)`` for an idea.

    ``version`` is ``None`` and the config is the deterministic default when the
    idea has no playbook yet. Used by the evidence, metrics, and outreach
    services so playbook loading has a single implementation.
    """
    latest = playbooks_repo.latest_playbook(conn, idea_id)
    if latest is None:
        return PlaybookConfig(), None
    return PlaybookConfig.model_validate_json(latest["config"]), latest["version"]


# --- seeding ---

def seed_ideas(conn, *, actor="user"):
    """Idempotently seed the seven idea/playbook pairs; returns a summary dict.

    Keyed by exact idea name: an existing idea with a seed name is left
    untouched, so re-running never duplicates an idea or adds a second version.
    All writes happen in one transaction.
    """
    created = 0
    try:
        for spec in SEED_PLAYBOOKS:
            if ideas_repo.find_idea_by_name(conn, spec["name"]) is not None:
                continue
            idea_id = _insert_idea(
                conn, name=spec["name"], hypothesis=spec["hypothesis"], actor=actor
            )
            config = PlaybookConfig(**playbook_fields(spec))
            _insert_playbook(conn, idea_id=idea_id, config=config, actor=actor)
            created += 1
        conn.commit()
        return {"created": created, "total": len(SEED_PLAYBOOKS)}
    except Exception:
        conn.rollback()
        raise
