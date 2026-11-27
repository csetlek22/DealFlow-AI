"""Shared identity helpers: name normalization, domain extraction, dedup keys."""

import re
from urllib.parse import urlsplit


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


def person_dedup_key(name, organization_id, linkedin_url=None):
    """Compute the materialized identity key for a person.

    ``linkedin_url`` is authoritative when present; otherwise identity falls back
    to a computed ``name:<normalized>|org:<organization_id>`` key.
    """
    if linkedin_url:
        return f"linkedin:{linkedin_url.strip().lower()}"
    return f"name:{normalize_name(name)}|org:{organization_id}"
