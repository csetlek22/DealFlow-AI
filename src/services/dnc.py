"""Shared Do-Not-Contact guard for the outreach-facing services (T4/D3).

A single source of truth for the person-level DNC check, so ``identity_service``,
``outreach_service``, and ``connection_service`` all refuse the same way. The
check reads the shared ``people`` row, so a DNC flag set by any one service (or
by an opt-out) blocks outreach across every idea and every entry point.
"""

from domain.connection_state import DoNotContactError, is_person_dnc
from storage.repositories import people as people_repo


def assert_person_not_dnc(conn, person_id, *, action="perform this outreach action"):
    """Raise ``DoNotContactError`` when a person is flagged do-not-contact.

    ``person_id`` may be ``None`` (an org-level prospect has no person yet), in
    which case there is no DNC to enforce.
    """
    if not person_id:
        return
    person = people_repo.get_person(conn, person_id)
    if is_person_dnc(person):
        reason = person["dnc_reason"] or "unspecified"
        raise DoNotContactError(
            f"Person {person_id} is do-not-contact (reason: {reason}); "
            f"cannot {action}."
        )
