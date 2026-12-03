"""Organization/person identity normalization and dedup decision (T2).

Pure logic, no I/O. Owns the shared identity helpers (name/domain/LinkedIn
normalization and the computed dedup keys) plus the organization match decision
that decides how an incoming organization relates to already-known rows.

Matching rules (issue #8):
- a website ``domain`` match is the same organization (hard dedup);
- a ``name_normalized`` match with no domain, or with a conflicting domain,
  is ambiguous and routes to review — never silently merged.
"""

import re
from enum import Enum
from urllib.parse import urlsplit


# --- normalization / identity keys ---

def normalize_name(value):
    """Normalize a name for exact duplicate matching.

    Lowercasing and stripping punctuation collapse formatting differences
    (case, commas, periods) so the same company written differently still
    matches. Matching is intentionally exact rather than fuzzy to avoid false
    positives.
    """
    value = (value or "").strip().lower()
    value = re.sub(r"[^\w\s]", " ", value, flags=re.UNICODE)
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def extract_domain(value):
    """Return the lowercased hostname for a URL or bare domain, else ''."""
    value = (value or "").strip()
    if not value:
        return ""

    if "://" not in value:
        value = "https://" + value

    try:
        host = urlsplit(value).netloc.lower()
    except Exception:
        return ""

    if host.startswith("www."):
        host = host[4:]

    return host


def email_domain(value):
    """Return the domain part of an email address, else ''."""
    value = (value or "").strip()
    if "@" not in value:
        return ""

    domain = value.rsplit("@", 1)[-1].strip().lower()
    return domain if ("." in domain and " " not in domain) else ""


def normalize_linkedin_url(value):
    """Return a canonical ``linkedin.com/in/<slug>`` identity key, else ``''``.

    Only personal LinkedIn profile URLs (``/in/<slug>`` on a LinkedIn host) are
    canonicalized. Unsupported patterns (company pages, other hosts, empty) are
    left un-canonicalized and yield ``''`` so callers fall back to another key.
    """
    value = (value or "").strip()
    if not value:
        return ""

    if "://" not in value:
        value = "https://" + value

    try:
        parts = urlsplit(value)
    except Exception:
        return ""

    host = (parts.netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host != "linkedin.com":
        return ""

    path = (parts.path or "").lower().rstrip("/")
    if not path.startswith("/in/"):
        return ""

    slug = path[len("/in/"):]
    if not slug:
        return ""

    return f"linkedin.com/in/{slug}"


def person_dedup_key(name, organization_id, linkedin_url=None):
    """Compute the materialized identity key for a person.

    A normalized LinkedIn profile URL is authoritative when present; otherwise
    identity falls back to a computed ``name:<normalized>|org:<organization_id>``
    key.
    """
    normalized = normalize_linkedin_url(linkedin_url) if linkedin_url else ""
    if normalized:
        return f"linkedin:{normalized}"
    return f"name:{normalize_name(name)}|org:{organization_id}"


# --- organization match decision ---

class DedupResolutionError(Exception):
    """A dedup review cannot be merged as requested (e.g. an identity clash).

    The review stays pending; the caller is expected to surface the message so
    a human can reconcile the records manually.
    """


class MatchDecision(str, Enum):
    HARD_MATCH = "hard_match"
    REVIEW = "review"
    NEW = "new"


class ReviewReason(str, Enum):
    NAME_WITHOUT_DOMAIN = "name_without_domain"
    CONFLICTING_DOMAIN = "conflicting_domain"


def classify_organization_match(existing_rows, *, name, domain):
    """Return ``(decision, reason)`` for an incoming organization.

    ``existing_rows`` is an iterable of candidate rows, each a mapping with at
    least ``name_normalized`` and ``domain``. The decision is:

    - ``HARD_MATCH``: some row shares the incoming non-empty ``domain``.
    - ``REVIEW``: no domain match, but some row shares the incoming
      normalized name (``NAME_WITHOUT_DOMAIN`` when the incoming has no domain,
      else ``CONFLICTING_DOMAIN``).
    - ``NEW``: neither.
    """
    name_normalized = normalize_name(name)
    domain = (domain or "").strip().lower()

    def _get(row, key):
        # Accepts both plain mappings and ``sqlite3.Row`` (which supports []
        # but not ``.get``).
        try:
            return row[key]
        except (KeyError, IndexError):
            return None

    if domain:
        for row in existing_rows:
            if (_get(row, "domain") or "").strip().lower() == domain:
                return MatchDecision.HARD_MATCH, None

    for row in existing_rows:
        if (_get(row, "name_normalized") or "") == name_normalized:
            reason = (
                ReviewReason.CONFLICTING_DOMAIN
                if domain
                else ReviewReason.NAME_WITHOUT_DOMAIN
            )
            return MatchDecision.REVIEW, reason

    return MatchDecision.NEW, None
