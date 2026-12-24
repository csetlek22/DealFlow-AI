"""Unit tests for the pure evidence/copilot domain rules (T6).

Covers evidence-class assignment (never merged), confidence defaults,
escalation detection (English + Turkish), opt-out/rejection detection, gap
analysis (not-yet-asked ranking), and single-question / not-a-repeat checks.
No I/O: all inputs are plain strings/lists.
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

from domain import evidence as ev


# --- evidence-class assignment ---


def test_classify_statement_with_quote_is_customer_statement_high():
    cls, confidence = ev.classify_claim(
        ev.STATEMENT, quote="it takes 3 hours", source_text="It takes 3 hours."
    )
    assert cls == ev.CUSTOMER_STATEMENT
    assert confidence == ev.HIGH


def test_classify_statement_quote_without_source_is_medium():
    # A non-empty quote we cannot verify against a source is not granted high.
    cls, confidence = ev.classify_claim(ev.STATEMENT, quote="it takes 3 hours")
    assert cls == ev.CUSTOMER_STATEMENT
    assert confidence == ev.MEDIUM


def test_classify_statement_without_quote_is_medium():
    cls, confidence = ev.classify_claim(ev.STATEMENT, quote=None)
    assert cls == ev.CUSTOMER_STATEMENT
    assert confidence == ev.MEDIUM


def test_classify_inference_is_ai_inference_low():
    cls, confidence = ev.classify_claim(ev.INFERENCE)
    assert cls == ev.AI_INFERENCE
    assert confidence == ev.LOW


def test_classify_rejects_unknown_kind():
    with pytest.raises(ev.InvalidEvidenceError):
        ev.classify_claim("fact")


def test_classify_quote_verified_against_source_is_high():
    cls, confidence = ev.classify_claim(
        ev.STATEMENT, quote="use spreadsheets", source_text="We use spreadsheets."
    )
    assert cls == ev.CUSTOMER_STATEMENT
    assert confidence == ev.HIGH


def test_classify_hallucinated_quote_is_not_high():
    cls, confidence = ev.classify_claim(
        ev.STATEMENT, quote="we have 500 employees", source_text="We use spreadsheets."
    )
    assert cls == ev.CUSTOMER_STATEMENT
    assert confidence == ev.MEDIUM


def test_classes_are_never_merged():
    # A statement and an inference must map to distinct classes.
    stmt_cls, _ = ev.classify_claim(ev.STATEMENT, quote="q")
    inf_cls, _ = ev.classify_claim(ev.INFERENCE)
    assert stmt_cls != inf_cls
    assert {stmt_cls, inf_cls} <= set(ev.EVIDENCE_CLASSES)


# --- evidence record validation ---


def test_assert_valid_evidence_accepts_all_canonical_values():
    ev.assert_valid_evidence(
        ev.CUSTOMER_STATEMENT, confidence=ev.HIGH, extraction_method=ev.LLM_STRUCTURED
    )


def test_assert_valid_evidence_rejects_bad_class():
    with pytest.raises(ev.InvalidEvidenceError):
        ev.assert_valid_evidence(
            "fact", confidence=ev.HIGH, extraction_method=ev.LLM_STRUCTURED
        )


def test_assert_valid_evidence_rejects_bad_confidence():
    with pytest.raises(ev.InvalidEvidenceError):
        ev.assert_valid_evidence(
            ev.CUSTOMER_STATEMENT, confidence="very-high", extraction_method=ev.LLM_STRUCTURED
        )


def test_assert_valid_evidence_rejects_bad_method():
    with pytest.raises(ev.InvalidEvidenceError):
        ev.assert_valid_evidence(
            ev.CUSTOMER_STATEMENT, confidence=ev.HIGH, extraction_method="gpt"
        )


# --- escalation detection ---


@pytest.mark.parametrize(
    "text,reason",
    [
        ("How much does your product cost?", "pricing"),
        ("Can you share your pricing?", "pricing"),
        ("We have a limited budget this quarter.", "budget"),
        ("We'd like to buy this for our team.", "purchase"),
        ("Can we schedule a call next week?", "meeting"),
        ("This involves confidential legal data.", "sensitive"),
        # Turkish
        ("Ürününüzün fiyatı ne kadar?", "pricing"),
        ("Bütçemiz bu çeyrekte sınırlı.", "budget"),
        ("Bunu ekibimiz için satın almak istiyoruz.", "purchase"),
        ("Gelecek hafta bir toplantı planlayabilir miyiz?", "meeting"),
        ("Bu gizli yasal verileri içeriyor.", "sensitive"),
    ],
)
def test_detect_escalation(text, reason):
    found, _ = ev.detect_escalation(text)
    assert found == reason


def test_detect_escalation_returns_none_when_absent():
    assert ev.detect_escalation("We currently use spreadsheets for RFQs.") is None


def test_detect_escalation_ignores_time_cost():
    # "costs us 3 hours" is a pain point (time), not a pricing request.
    assert ev.detect_escalation("It costs us 3 hours to respond.") is None


def test_detect_escalation_ignores_outbound_call():
    # "call 10 suppliers" describes their own workflow, not a meeting request.
    assert ev.detect_escalation("We call about 10 suppliers a week.") is None


def test_detect_escalation_ignores_internal_sync_and_talk():
    assert ev.detect_escalation("Let me sync my notes first.") is None
    assert ev.detect_escalation("We need to talk through the docs.") is None


def test_detect_escalation_ignores_buying_supplies():
    # "buy supplies" describes the contact's own procurement workflow, not
    # purchase intent toward our product.
    assert ev.detect_escalation("I buy supplies from vendors weekly.") is None


def test_detect_escalation_ignores_purchasing_materials():
    assert ev.detect_escalation("We purchase raw materials in bulk.") is None


def test_detect_escalation_ignores_turkish_quote_request_workflow():
    # "teklif taleplerini yönetiyoruz" describes the contact's own RFQ
    # workflow ("we manage quote requests"), not a pricing request toward us.
    assert ev.detect_escalation("Evet, teklif taleplerini manuel olarak yönetiyoruz.") is None


@pytest.mark.parametrize(
    "text,reason",
    [
        ("Can you call me tomorrow?", "meeting"),
        ("Could you give me a call this week?", "meeting"),
        ("What does it cost per month?", "pricing"),
        ("We'd like to book a demo.", "meeting"),
        ("We'd like to purchase your solution.", "purchase"),
        ("I want to buy from you.", "purchase"),
    ],
)
def test_detect_escalation_phrase_true_positives(text, reason):
    found, _ = ev.detect_escalation(text)
    assert found == reason


# --- opt-out / rejection detection ---


@pytest.mark.parametrize(
    "text",
    [
        "Please stop contacting me.",
        "Do not contact me again.",
        "I am not interested.",
        # Turkish
        "Lütfen benimle iletişime geçme.",
        "İlgilenmiyorum, teşekkürler.",
    ],
)
def test_detect_opt_out(text):
    assert ev.detect_opt_out(text) is not None


def test_detect_opt_out_returns_none_when_absent():
    assert ev.detect_opt_out("Yes, manual RFQ processing is our biggest pain.") is None


def test_detect_opt_out_ignores_ambiguous_stop_substring():
    # "stop" inside a non-opt-out phrase must not set stop.
    assert ev.detect_opt_out("How do I stop wasting time on RFQs?") is None


def test_detect_opt_out_ignores_bare_turkish_stop():
    # "durdur" inside a negated phrase ("don't want to stop") must not set stop.
    assert ev.detect_opt_out("Süreci durdurmak istemiyorum.") is None


def test_detect_opt_out_ignores_turkish_feature_not_wanted():
    # bare "istemiyorum" ("I don't want") is too ambiguous to gate on.
    assert ev.detect_opt_out("Bu özelliği istemiyorum.") is None


def test_detect_opt_out_matches_explicit_turkish_stop():
    assert ev.detect_opt_out("Lütfen iletişimi durdurun.") is not None


# --- gap analysis ---


def test_missing_information_ranks_required_evidence_first():
    missing = ev.compute_missing_information(
        discovery_questions=["What tooling do you use?"],
        required_evidence=["Current process", "Weekly volume"],
        asked_texts=[],
    )
    assert missing == ["Current process", "Weekly volume", "What tooling do you use?"]


def test_missing_information_skips_already_asked():
    missing = ev.compute_missing_information(
        discovery_questions=["What tooling do you use?"],
        required_evidence=["Current process"],
        asked_texts=["Can you walk me through your current process?"],
    )
    assert "Current process" not in missing
    assert missing == ["What tooling do you use?"]


def test_missing_information_empty_when_all_asked():
    missing = ev.compute_missing_information(
        discovery_questions=["Current process"],
        required_evidence=[],
        asked_texts=["Current process"],
    )
    assert missing == []


def test_top_question_returns_first_or_none():
    assert ev.top_question(["a", "b"]) == "a"
    assert ev.top_question([]) is None


# --- paraphrase-aware gap analysis ---


def test_is_paraphrase_detects_obvious_rewordings():
    assert ev.is_paraphrase("What is your current process?", "Current process")
    assert ev.is_paraphrase(
        "What does your current process look like?",
        "What is your current process?",
    )
    assert ev.is_paraphrase("Weekly volume", "What is your weekly volume?")


def test_is_paraphrase_handles_simple_inflections():
    # "currently" is a simple inflection of "current"; the item is still covered.
    assert ev.is_paraphrase(
        "Current process", "What does your process currently look like?"
    )


def test_is_paraphrase_distinguishes_different_topics():
    assert not ev.is_paraphrase(
        "What is your current process?", "What tooling do you use?"
    )
    assert not ev.is_paraphrase("What is your current process?", "What is your budget?")


def test_missing_information_skips_paraphrased_question():
    missing = ev.compute_missing_information(
        discovery_questions=["Current process"],
        required_evidence=[],
        asked_texts=["What does your process currently look like?"],
    )
    assert missing == []


def test_missing_information_skips_evidence_covered_item():
    missing = ev.compute_missing_information(
        discovery_questions=[],
        required_evidence=["Weekly volume"],
        evidence_texts=["Our weekly volume is about 50 quotes."],
    )
    assert missing == []


def test_missing_information_keeps_legitimate_clarification():
    missing = ev.compute_missing_information(
        discovery_questions=["What tooling do you use?"],
        required_evidence=[],
        asked_texts=["What is your current process?"],
    )
    assert missing == ["What tooling do you use?"]


# --- single-question + not-a-repeat ---


def test_assert_single_question_passes_for_one_question():
    ev.assert_single_question("What does your current process look like?")


def test_assert_single_question_rejects_two_questions():
    with pytest.raises(ev.InvalidEvidenceError):
        ev.assert_single_question("What is your process? And what does it cost?")


def test_assert_single_question_rejects_two_clauses_one_mark():
    with pytest.raises(ev.InvalidEvidenceError):
        ev.assert_single_question("What is your process and what does it cost?")


def test_assert_single_question_rejects_turkish_two_clauses_one_mark():
    with pytest.raises(ev.InvalidEvidenceError):
        ev.assert_single_question("Süreciniz nedir ve ne kadara mal oluyor?")


def test_assert_single_question_allows_multiple_objects_one_question():
    ev.assert_single_question("What is your name and title?")


def test_is_repeat_matches_normalized_prior():
    assert ev.is_repeat("  what  is your process? ", ["What is your process?"])


def test_is_repeat_false_for_new_text():
    assert not ev.is_repeat("How many quotes per week?", ["What is your process?"])


def test_is_repeat_matches_paraphrase_not_just_exact():
    assert ev.is_repeat(
        "What is your current process?",
        ["Can you tell me about your current process?"],
    )


def test_is_repeat_false_for_clarification():
    assert not ev.is_repeat(
        "What tooling do you use?", ["What is your current process?"]
    )
