"""Tests for shared identity helpers (normalization, domains, dedup keys)."""

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from storage.identities import (
    email_domain,
    extract_domain,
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
        == "linkedin:https://linkedin.com/in/jane"
    )


def test_person_dedup_key_falls_back_to_name_and_org():
    assert person_dedup_key(" Jane ", "org-1") == "name:jane|org:org-1"
