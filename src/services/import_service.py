"""One-time imports into the local SQLite store (idempotent, read-only source).

Generic CSV, LinkedIn Connections export, and the optional read-only Notion CRM
import all feed the same shared identity/dedup pipeline. Imports never call the
network and never write back to the source.

Every import returns a per-row report rather than raising on the first bad row:
a row is ``created``, ``matched`` (dedup collapsed it), ``skipped`` (with a
reason) or ``error`` (with a reason). Unsupported columns are reported by name
and ignored — never guessed. Re-importing the same file is idempotent
(acceptance scenario 13): domainless organizations are anchored by a
deterministic, file-scoped ``source_key`` and people by the shared person dedup
key.
"""

import csv
import hashlib
import io

from domain.connection_state import (
    ConcurrentOutreachViolation,
    InvalidTransition,
    assert_attachable_state,
)
from domain.dedup import extract_domain, normalize_name, person_dedup_key
from integrations.notion import read_crm_pages
from services import idea_service, identity_service
from storage.repositories import audit as audit_repo
from storage.repositories import people as people_repo
from storage.repositories.organizations import upsert_organization

# Accepted header spellings -> canonical field. Anything not listed is reported
# as an unsupported column and ignored.
_HEADER_ALIASES = {
    "company": "company",
    "company_name": "company",
    "organization": "company",
    "organization_name": "company",
    "org": "company",
    "org_name": "company",
    "account": "company",
    "account_name": "company",
    "domain": "domain",
    "company_domain": "domain",
    "website": "website",
    "company_website": "website",
    "person": "person_name",
    "person_name": "person_name",
    "name": "person_name",
    "full_name": "person_name",
    "contact": "person_name",
    "contact_name": "person_name",
    "contact_full_name": "person_name",
    "first_name": "first_name",
    "last_name": "last_name",
    "title": "title",
    "position": "title",
    "role": "title",
    "job_title": "title",
    "headline": "title",
    "linkedin": "linkedin_url",
    "linkedin_url": "linkedin_url",
    "linkedin_profile": "linkedin_url",
    "linkedin_profile_url": "linkedin_url",
    "profile_url": "linkedin_url",
    "url": "linkedin_url",
    "email": "email",
    "contact_email": "email",
    "work_email": "email",
    "email_address": "email",
    "idea": "idea_name",
    "idea_name": "idea_name",
    "state": "state",
    "status": "state",
    "existing_connection": "existing_connection",
    "connected": "existing_connection",
    "already_connected": "existing_connection",
    "is_connection": "existing_connection",
}

_TRUTHY = {"1", "true", "yes", "y", "connected", "existing"}


def _normalize_header(header):
    return (header or "").strip().lower().replace("-", "_").replace(" ", "_")


def _field_map(original_headers):
    """Return (canonical header map, list of unsupported original headers)."""
    field_map = {}
    unsupported = []
    for header in original_headers:
        canonical = _HEADER_ALIASES.get(_normalize_header(header))
        if canonical is None:
            if header and header.strip():
                unsupported.append(header.strip())
        else:
            field_map[header] = canonical
    return field_map, unsupported


def _canonical_row(raw, field_map):
    row = {}
    for header, canonical in field_map.items():
        value = (raw.get(header) or "").strip()
        if value and not row.get(canonical):
            row[canonical] = value
    if not row.get("person_name"):
        first = row.get("first_name", "")
        last = row.get("last_name", "")
        joined = f"{first} {last}".strip()
        if joined:
            row["person_name"] = joined
    return row


def _idea_lookup(conn):
    return {
        (idea["name"] or "").strip().lower(): idea["id"]
        for idea in idea_service.list_ideas(conn)
    }


def _is_truthy(value):
    return (value or "").strip().lower() in _TRUTHY


def _report_row(line, status, *, reason=None, organization_id=None,
                person_id=None, prospect_id=None, review_required=False):
    return {
        "row": line,
        "status": status,
        "reason": reason,
        "organization_id": organization_id,
        "person_id": person_id,
        "prospect_id": prospect_id,
        "review_required": review_required,
    }


def _matches_dnc_person(conn, row):
    """True when a row hints at (or confidently matches) a DNC person.

    Email is treated only as a hint: a match means "do not import", never
    "merge these two people". A normalized LinkedIn URL is a stable identity and
    is checked too. Ambiguous email matches are resolved conservatively (skip).
    """
    email = (row.get("email") or "").strip()
    if email and people_repo.find_dnc_by_email(conn, email):
        return True

    linkedin = (row.get("linkedin_url") or "").strip()
    if linkedin:
        key = person_dedup_key(row.get("person_name", ""), None, linkedin)
        match = people_repo.find_by_dedup_key(conn, key)
        if match is not None:
            person = people_repo.get_person(conn, match["id"])
            if person is not None and person["do_not_contact"]:
                return True
    return False


def _import_canonical_rows(conn, rows, *, idea_id, actor, source_name):
    """Import already-canonical rows; returns the per-row report."""
    needs_idea_lookup = idea_id is None and any(row.get("idea_name") for row in rows)
    ideas_by_name = _idea_lookup(conn) if needs_idea_lookup else {}

    report = {
        "seen": len(rows),
        "created": 0,
        "matched": 0,
        "skipped": 0,
        "errors": 0,
        "unsupported_columns": [],
        "rows": [],
    }

    for line, row in enumerate(rows, start=1):
        try:
            target_idea_id = idea_id
            if target_idea_id is None and row.get("idea_name"):
                target_idea_id = ideas_by_name.get(
                    row["idea_name"].strip().lower()
                )
                if target_idea_id is None:
                    report["skipped"] += 1
                    report["rows"].append(
                        _report_row(line, "skipped", reason="unknown_idea")
                    )
                    continue
            if target_idea_id is None:
                report["skipped"] += 1
                report["rows"].append(
                    _report_row(line, "skipped", reason="no_idea")
                )
                continue

            company = row.get("company", "").strip()
            if not company:
                report["skipped"] += 1
                report["rows"].append(
                    _report_row(line, "skipped", reason="missing_organization")
                )
                continue

            person_name = row.get("person_name", "").strip()
            if not person_name:
                report["skipped"] += 1
                report["rows"].append(
                    _report_row(line, "skipped", reason="missing_person")
                )
                continue

            if _matches_dnc_person(conn, row):
                report["skipped"] += 1
                report["rows"].append(
                    _report_row(line, "skipped", reason="do_not_contact")
                )
                continue

            state = (row.get("state") or "DISCOVERED").strip().upper()
            try:
                assert_attachable_state(state)
            except InvalidTransition:
                report["errors"] += 1
                report["rows"].append(
                    _report_row(line, "error", reason=f"invalid_state: {state}")
                )
                continue

            domain = (row.get("domain") or "").strip().lower() or None
            if domain is None and row.get("website"):
                domain = extract_domain(row["website"])
            source_key = None
            if domain is None:
                # Anchor domainless organizations to this exact file so that
                # re-importing the same file is idempotent, while a *different*
                # source with the same name still routes to the dedup review
                # queue instead of silently merging (T2).
                source_key = f"csv:{source_name}:{normalize_name(company)}"

            org = identity_service.add_organization(
                conn,
                name=company,
                domain=domain,
                website=row.get("website") or None,
                source_key=source_key,
                actor=actor,
            )
            person_id, _ = identity_service.add_person(
                conn,
                name=person_name,
                organization_id=org.id,
                title=row.get("title") or None,
                linkedin_url=row.get("linkedin_url") or None,
                email=row.get("email") or None,
                actor=actor,
            )
            existing_connection = _is_truthy(row.get("existing_connection"))
            result = identity_service.attach_person_to_idea(
                conn,
                idea_id=target_idea_id,
                organization_id=org.id,
                person_id=person_id,
                state=state,
                actor=actor,
                existing_connection=existing_connection,
            )
        except (InvalidTransition, ConcurrentOutreachViolation, ValueError) as exc:
            report["errors"] += 1
            report["rows"].append(_report_row(line, "error", reason=str(exc)))
            continue

        status = "created" if result["created"] else "matched"
        report[status] += 1
        report["rows"].append(
            _report_row(
                line,
                status,
                organization_id=org.id,
                person_id=person_id,
                prospect_id=result["id"],
                review_required=result.get("review_required", False),
            )
        )

    return report


def import_csv(conn, csv_text, *, idea_id=None, actor="import"):
    """Import a generic CSV into organizations, people, and prospects.

    Header spelling is case/space insensitive. A row must resolve an idea
    (``idea_id`` argument or an ``idea`` column). Idempotent: re-importing the
    same text creates nothing new. Unsupported columns are reported and
    ignored. Per-row problems are reported, never silently dropped.
    """
    reader = csv.DictReader(io.StringIO(csv_text or ""))
    original_headers = list(reader.fieldnames or [])
    field_map, unsupported = _field_map(original_headers)

    rows = [_canonical_row(raw, field_map) for raw in reader]

    fingerprint = hashlib.sha256((csv_text or "").encode("utf-8")).hexdigest()[:16]
    report = _import_canonical_rows(
        conn, rows, idea_id=idea_id, actor=actor, source_name=fingerprint
    )
    report["unsupported_columns"] = unsupported
    return report


def import_linkedin_connections(conn, csv_text, *, idea_id=None, actor="import"):
    """Import a LinkedIn Connections export into the shared identity graph.

    The export is a **static snapshot of already-established connections** — not
    a live sync and not scraped. No network call is made. Contacts feed the same
    idempotent pipeline as a generic CSV.
    """
    from integrations.linkedin_import import parse_connections_csv

    rows = []
    for contact in parse_connections_csv(csv_text or ""):
        name = " ".join(
            part
            for part in (contact.get("first_name"), contact.get("last_name"))
            if part
        ).strip()
        rows.append(
            {
                "company": (contact.get("company") or "").strip(),
                "person_name": name,
                "title": (contact.get("position") or "").strip(),
                "linkedin_url": (contact.get("url") or "").strip(),
                "email": (contact.get("email") or "").strip(),
                "existing_connection": "true",
            }
        )

    fingerprint = hashlib.sha256((csv_text or "").encode("utf-8")).hexdigest()[:16]
    report = _import_canonical_rows(
        conn,
        rows,
        idea_id=idea_id,
        actor=actor,
        source_name=f"linkedin:{fingerprint}",
    )
    report["unsupported_columns"] = []
    return report


def import_notion_crm(conn, notion_client, database_id):
    """Import Notion CRM pages into ``organizations``. Idempotent and read-only.

    Each page's Notion id is used as a stable ``source_key``, so re-running the
    import (or re-importing the same page) creates no duplicates even when a page
    has no domain. Pages without a stable id fall back to domain-first dedup, and
    a domain-less name match routes to the review queue rather than merging. The
    Notion database is never written to. Each import writes an audit event in the
    same transaction as the organization mutation (D5).
    """
    pages = read_crm_pages(notion_client, database_id)
    imported = 0
    for page in pages:
        source_key = f"notion:{page['id']}" if page.get("id") else None
        org_id, created = upsert_organization(
            conn,
            name=page["name"],
            domain=page["domain"] or None,
            source_key=source_key,
        )
        audit_repo.write_audit(
            conn,
            entity_type="organization",
            entity_id=org_id,
            action="organization_created" if created else "organization_matched",
            actor="import",
            metadata={"source_key": source_key} if source_key else None,
        )
        if created:
            imported += 1
    conn.commit()
    return {"imported": imported, "seen": len(pages)}
