"""Tests for the pure organization dedup decision (T2)."""

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from domain.dedup import (
    MatchDecision,
    ReviewReason,
    classify_organization_match,
)


def _row(name_normalized, domain=""):
    return {"name_normalized": name_normalized, "domain": domain}


def test_domain_match_is_hard_dedup():
    rows = [_row("acme inc", "acme.com")]
    decision, reason = classify_organization_match(
        rows, name="Acme, Inc.", domain="acme.com"
    )
    assert decision is MatchDecision.HARD_MATCH
    assert reason is None


def test_name_without_domain_is_review():
    rows = [_row("acme inc", "")]
    decision, reason = classify_organization_match(rows, name="Acme Inc", domain="")
    assert decision is MatchDecision.REVIEW
    assert reason is ReviewReason.NAME_WITHOUT_DOMAIN


def test_conflicting_domain_is_review():
    rows = [_row("acme inc", "acme.com")]
    decision, reason = classify_organization_match(
        rows, name="Acme Inc", domain="acme.eu"
    )
    assert decision is MatchDecision.REVIEW
    assert reason is ReviewReason.CONFLICTING_DOMAIN


def test_no_match_is_new():
    decision, reason = classify_organization_match([], name="Acme Inc", domain="")
    assert decision is MatchDecision.NEW
    assert reason is None


def test_domain_match_wins_over_name_match():
    rows = [_row("acme inc", "acme.com"), _row("acme inc", "acme.eu")]
    decision, reason = classify_organization_match(
        rows, name="Acme Inc", domain="acme.eu"
    )
    assert decision is MatchDecision.HARD_MATCH
    assert reason is None
