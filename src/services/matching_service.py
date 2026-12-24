"""Person/prospect matching service (T3 / ticket #29).

Links LinkedIn conversations to existing Person/Prospect records by LinkedIn
profile URL. If no match exists, creates new Person and Prospect records while
enforcing the one-person-one-Idea rule.

Used by the Chrome extension sync endpoint (spec #26) to auto-resolve
conversation participants to prospect records.
"""

from domain.connection_state import ConcurrentOutreachViolation
from services import identity_service
from storage.repositories import people as people_repo
from storage.repositories import prospects as prospects_repo


# -- default idea for auto-matching --

_DEFAULT_IDEA_KEY = "extension_sync_default_idea"


def set_default_idea(conn, idea_id):
    """Set the default idea for auto-matching extension sync conversations.

    Stored in ``extension_config`` so the sync endpoint can auto-attach new
    prospects to the active idea without requiring the user to specify it.
    """
    conn.execute(
        "INSERT INTO extension_config (id, key, selectors_json, version, created_at, updated_at) "
        "VALUES ('default', 'default_idea', '{}', 1, datetime('now'), datetime('now')) "
        "ON CONFLICT(id) DO UPDATE SET updated_at = datetime('now')",
    )
    conn.execute(
        "UPDATE extension_config SET selectors_json = json_patch(selectors_json, ?) "
        "WHERE id = 'default'",
        (f'{{"default_idea_id": "{idea_id}"}}',),
    )
    conn.commit()


def get_default_idea(conn):
    """Return the default idea_id, or None if not set."""
    row = conn.execute(
        "SELECT selectors_json FROM extension_config WHERE id = 'default'"
    ).fetchone()
    if row is None:
        return None
    import json
    selectors = json.loads(row["selectors_json"])
    return selectors.get("default_idea_id")


# -- matching logic --


def match_or_create_prospect(
    conn,
    *,
    linkedin_url,
    name,
    idea_id,
    actor="extension",
):
    """Match a LinkedIn URL to an existing person/prospect, or create new records.

    Returns a dict with:
    - ``matched``: True if an existing person was found, False if created.
    - ``created``: True if a new prospect was created, False if reused.
    - ``person_id``: The matched/created person's id.
    - ``prospect_id``: The matched/created prospect's id (or None if person
      exists but has no prospect for this idea).

    Raises ``ConcurrentOutreachViolation`` if the person is already attached to
    a different idea (one-person-one-Idea rule).
    """
    # Normalize the URL for lookup.
    from domain.dedup import normalize_linkedin_url
    normalized = normalize_linkedin_url(linkedin_url)
    if not normalized:
        raise ValueError(f"Invalid LinkedIn URL: {linkedin_url!r}")

    # Step 1: Look up existing person by LinkedIn URL.
    existing_person = people_repo.find_by_linkedin_url(conn, linkedin_url)

    if existing_person is not None:
        # Person exists. Check if they have a prospect for this idea.
        existing_prospect = prospects_repo.find_by_idea_and_person(
            conn, idea_id, existing_person["id"]
        )

        if existing_prospect is not None:
            # Already attached to this idea (idempotent).
            return {
                "matched": True,
                "created": False,
                "person_id": existing_person["id"],
                "prospect_id": existing_prospect["id"],
            }

        # Person exists but not attached to this idea. Enforce one-person-one-Idea.
        any_prospect = prospects_repo.find_by_person(conn, existing_person["id"])
        if any_prospect is not None:
            # Person has a prospect in a different idea.
            raise ConcurrentOutreachViolation(
                f"Person {existing_person['id']} is already attached to another idea; "
                "the one-person-one-Idea rule allows a single Idea per person."
            )

        # Person exists but has no prospect at all. Attach to this idea.
        result = identity_service.attach_person_to_idea(
            conn,
            idea_id=idea_id,
            organization_id=existing_person["organization_id"],
            person_id=existing_person["id"],
            state="DISCOVERED",
            actor=actor,
        )
        return {
            "matched": True,
            "created": result.get("created", False),
            "person_id": existing_person["id"],
            "prospect_id": result["id"],
        }

    # Step 2: No existing person. Create new records.

    # Create a minimal organization if none provided.
    org = identity_service.add_organization(
        conn,
        name="Unknown",
        actor=actor,
    )

    # Create the person.
    person_id, _ = identity_service.add_person(
        conn,
        name=name,
        organization_id=org.id,
        linkedin_url=linkedin_url,
        actor=actor,
    )

    # Attach the person to the idea as a prospect.
    result = identity_service.attach_person_to_idea(
        conn,
        idea_id=idea_id,
        organization_id=org.id,
        person_id=person_id,
        state="DISCOVERED",
        actor=actor,
    )

    return {
        "matched": False,
        "created": result.get("created", True),
        "person_id": person_id,
        "prospect_id": result["id"],
    }
