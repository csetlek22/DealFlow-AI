"""Tests for shared identity helpers (normalization, domains, dedup keys)."""

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from domain.dedup import (
    email_domain,
    extract_domain,
    normalize_linkedin_url,
    normalize_name,
    person_dedup_key,
)


def test_normalize_name_collapses_case_and_punctuation():
    assert normalize_name("  Acme, Inc.  ") == "acme inc"
    assert normalize_name("ACME-INC") == "acme inc"
    assert normalize_name(None) == ""
    assert normalize_name("") == ""


def test_extract_domain_from_url_and_bare_domain():
    assert extract_domain("https://www.Acme.com/contact") == "acme.com"
    assert extract_domain("acme.com") == "acme.com"
    assert extract_domain("") == ""
    assert extract_domain(None) == ""


def test_email_domain():
    assert email_domain("jane@acme.com") == "acme.com"
    assert email_domain("JANE@ACME.COM") == "acme.com"
    assert email_domain("not-an-email") == ""
    assert email_domain("") == ""


def test_person_dedup_key_prefers_linkedin():
    assert (
        person_dedup_key("Jane", "org-1", "https://linkedin.com/in/jane")
        == "linkedin:linkedin.com/in/jane"
    )


def test_person_dedup_key_falls_back_to_name_and_org():
    assert person_dedup_key(" Jane ", "org-1") == "name:jane|org:org-1"


def test_normalize_linkedin_url_canonicalizes_in_profile():
    assert (
        normalize_linkedin_url("https://www.linkedin.com/in/JaneDoe/?utm=x#s")
        == "linkedin.com/in/janedoe"
    )
    assert (
        normalize_linkedin_url("https://linkedin.com/in/jane/")
        == "linkedin.com/in/jane"
    )
    assert normalize_linkedin_url("linkedin.com/in/jane") == "linkedin.com/in/jane"


def test_normalize_linkedin_url_rejects_unsupported_patterns():
    assert normalize_linkedin_url("https://linkedin.com/company/acme") == ""
    assert normalize_linkedin_url("https://example.com/in/jane") == ""
    assert normalize_linkedin_url("") == ""
    assert normalize_linkedin_url(None) == ""
