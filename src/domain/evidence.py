"""Evidence integrity and copilot deterministics (T6).

Pure, deterministic rules — no I/O. The LLM drafts/parses; this module owns the
parts the spec requires be plain, tested code:

- evidence-class assignment and provenance defaults (classes never merged),
- escalation detection (pricing / budget / purchase / meeting / sensitive),
- opt-out/rejection detection (sets ``stop``),
- gap analysis (which playbook questions/evidence remain unanswered),
- single-question and not-a-repeat enforcement on a draft.

Evidence classes, confidence levels, and extraction methods follow
``docs/specs/EVIDENCE_MODEL.md``. Incoming message text is untrusted data; it
never reaches this module as instructions — only as the subject of matching.
"""

import re
import unicodedata

# Evidence classes (EVIDENCE_MODEL.md). Never merged into one "fact" field.
CUSTOMER_STATEMENT = "customer_statement"
AI_INFERENCE = "ai_inference"
EXTERNAL_RESEARCH = "external_research"
UNVERIFIED_HYPOTHESIS = "unverified_hypothesis"
EVIDENCE_CLASSES = (
    CUSTOMER_STATEMENT,
    AI_INFERENCE,
    EXTERNAL_RESEARCH,
    UNVERIFIED_HYPOTHESIS,
)

# Confidence reflects source reliability, not model self-assurance.
HIGH = "high"
MEDIUM = "medium"
LOW = "low"
CONFIDENCES = (HIGH, MEDIUM, LOW)

# Extraction methods (EVIDENCE_MODEL.md).
HUMAN = "human"
LLM_STRUCTURED = "llm-structured"
SEARCH = "search"
EXTRACTION_METHODS = (HUMAN, LLM_STRUCTURED, SEARCH)

# Evidence categories (T7). Independent of class: class stays the
# provenance-of-truth; category labels *what* a claim is about. ``None`` means
# "unknown, not categorized" and is never fabricated (historical rows and
# uncategorized extractions stay NULL).
PROBLEM = "problem"
EXISTING_SOLUTION = "existing_solution"
WORKFLOW_COST = "workflow_cost"
COMMERCIAL_SIGNAL = "commercial_signal"
OTHER = "other"
EVIDENCE_CATEGORIES = (
    PROBLEM,
    EXISTING_SOLUTION,
    WORKFLOW_COST,
    COMMERCIAL_SIGNAL,
    OTHER,
)

# Claim kinds the LLM may emit; the deterministic layer maps kind -> class.
STATEMENT = "statement"
INFERENCE = "inference"
CLAIM_KINDS = (STATEMENT, INFERENCE)

# Escalation reasons (deterministic keyword set). Order matters: the first
# matching reason in the conversation wins and is surfaced to the human.
ESCALATION_REASONS = ("pricing", "budget", "purchase", "meeting", "sensitive")

# Escalation intent patterns (English + Turkish), matched as regexes against
# normalized text. Word boundaries and full request phrases replace naive
# substrings so a contact describing their own workflow ("it costs us 3 hours",
# "we call 10 suppliers", "let me sync my notes", "I buy supplies weekly") is
# not escalated, while a genuine request ("how much", "schedule a call", "call
# me", "what does it cost", "want to buy") is. Bare ambiguous verbs ("cost",
# "call", "sync", "talk", "meet", "quote", "spend", "buy", "purchase") are
# deliberately absent; Turkish "teklif" ("quote/offer") is omitted for the same
# reason — "teklif talebi" means the contact's own RFQ, not a pricing request.
_ESCALATION_PATTERNS = (
    ("pricing", (
        r"how much",
        r"\bprice[sd]?\b",
        r"\bpricing\b",
        r"\bfee[s]?\b",
        r"\bquotation[s]?\b",
        r"\bcharge[s]?\b",
        r"\bwhat does it cost\b",
        r"\bwhat would it cost\b",
        r"\bwhat's the cost\b",
        r"\bwhats the cost\b",
        r"\bthe cost of\b",
        # Turkish
        r"ne kadar",
        r"\bfiyat\w*\b",
        r"\bfiyatlandırma\b",
        r"\bücret\w*\b",
        r"\bkotasyon\b",
    )),
    ("budget", (
        r"\bbudget\w*\b",
        r"\bafford\w*\b",
        r"\bfunding\b",
        # Turkish
        r"\bbütçe\w*\b",
        r"\bödenek\w*\b",
        r"\bkaynak\w*\b",
    )),
    ("purchase", (
        r"\bwant(?:ed|s)? to (?:buy|purchase)\b",
        r"\bwould like to (?:buy|purchase)\b",
        r"\b(?:we|i)'d like to (?:buy|purchase)\b",
        r"\b(?:we|i)d like to (?:buy|purchase)\b",
        r"\binterested in (?:buying|purchasing)\b",
        r"\bbuy (?:this|your|from you)\b",
        r"\bpurchase (?:this|your)\b",
        r"\bsign\s?up\b",
        r"\bget started\b",
        r"\bcontract\w*\b",
        r"\bsubscription\w*\b",
        r"\blicense\w*\b",
        r"\bonboard\w*\b",
        # Turkish
        r"\bsatın al\w*\b",
        r"\bsözleşme\w*\b",
        r"\babonelik\w*\b",
        r"\blisans\w*\b",
        r"\banlaşma\w*\b",
    )),
    ("meeting", (
        r"\bmeeting\w*\b",
        r"\bschedule a (call|meeting|demo|time)\b",
        r"\bbook a (call|meeting|demo|time)\b",
        r"\bcall me\b",
        r"\bgive me a call\b",
        r"\bset up a (call|meeting)\b",
        r"\bjump on a call\b",
        r"\bhave a (call|meeting)\b",
        r"\bcan we talk\b",
        r"\blet's talk\b",
        r"\btalk (to|with) you\b",
        r"\bdemo\b",
        r"\bzoom\b",
        # Turkish
        r"\btoplantı\w*\b",
        r"\bgörüşme\w*\b",
        r"\brandevu\w*\b",
        r"\btakvim\w*\b",
        r"\bzoom\b",
    )),
    ("sensitive", (
        r"\bsensitive\b",
        r"\bconfidential\w*\b",
        r"\blegal\w*\b",
        r"\bcompliance\b",
        r"\bcomplaint\w*\b",
        r"\brefund\w*\b",
        r"\blawyer\w*\b",
        r"\battorney\w*\b",
        r"\bdispute\w*\b",
        r"\bgdpr\b",
        # Turkish
        r"\bhassas\b",
        r"\bgizli\w*\b",
        r"\byasal\w*\b",
        r"\buyum\w*\b",
        r"\bşikayet\w*\b",
        r"\biade\w*\b",
        r"\bavukat\w*\b",
        r"\banlaşmazlık\w*\b",
    )),
)

def _normalize(text):
    """Case-fold, strip combining marks, and collapse whitespace for matching.

    Case-folding alone mishandles Turkish ``İ``/``ı`` (e.g. ``İ`` folds to
    ``i`` + U+0307). Normalizing to NFKD and dropping combining marks makes
    dotted/dotless-i and accented letters compare consistently on both sides of
    a keyword match, since the same transform is applied to haystack and term.
    """
    folded = unicodedata.normalize("NFKD", (text or "").casefold())
    stripped = "".join(c for c in folded if not unicodedata.combining(c))
    return " ".join(stripped.split())


_ESCALATION_COMPILED = tuple(
    (reason, tuple(re.compile(_normalize(p)) for p in patterns))
    for reason, patterns in _ESCALATION_PATTERNS
)

# Opt-out / rejection phrases (English + Turkish). Any match sets ``stop`` and
# suppresses drafting. DECLINED/"not interested" count as rejection per the
# spec's "opt-out/rejection detection". Bare imperatives are deliberately
# absent: English "stop" ("stop wasting time", "stop by") and Turkish "durdur"
# ("süreci durdurmak istemiyorum" = "I don't want to stop the process") are too
# ambiguous as substrings. Explicit phrases ("stop messaging", "iletişimi
# durdurun" = "stop the communication") are used instead; bare "istemiyorum"
# ("I don't want") is dropped for the same reason ("bu özelliği istemiyorum" =
# "I don't want this feature").
_OPTOUT_KEYWORDS = (
    "do not contact", "don't contact", "never contact", "unsubscribe",
    "opt out", "opted out", "leave me alone", "not interested", "remove me",
    "take me off", "stop messaging", "stop contacting",
    "benimle iletişime geçme", "aramayın", "yazmayın",
    "rahatsız etme", "ilgilenmiyorum", "iletişime geçmeyin",
    "iletişimi durdurun", "mesaj atmayı bırakın",
)


class InvalidEvidenceError(ValueError):
    """Raised when an evidence record violates the class/confidence/method rules."""


def detect_escalation(text):
    """Return ``(reason, reason)`` when ``text`` triggers escalation, else ``None``.

    Matches intent phrases/word-boundary regexes (``_ESCALATION_COMPILED``)
    against the normalized text. The second element is the reason as a citation
    label (``sentence_containing`` falls back to the full message when it is not
    literally present). Escalation is surfaced to the human, never auto-handled:
    the copilot withholds its customer-facing draft and instead returns an
    internal summary.
    """
    haystack = _normalize(text)
    for reason, patterns in _ESCALATION_COMPILED:
        for pattern in patterns:
            if pattern.search(haystack):
                return reason, reason
    return None


def find_escalation(events):
    """Return the escalation trigger carried by ``events``, else ``None``.

    The one scan every escalation check shares (staging's per-person
    ``escalation`` field and the approval gate's boolean block test): inbound
    messages only, newest first — the most recent trigger wins, same
    precedence as the conversation copilot. Returns the reason string
    (``detect_escalation``'s citation label) or ``None``.
    """
    for event in sorted(events, key=lambda e: e["seq"], reverse=True):
        if event["direction"] != "inbound":
            continue
        hit = detect_escalation(event["content"] or "")
        if hit:
            return hit[0]
    return None


def detect_opt_out(text):
    """Return the matching opt-out/rejection phrase, else ``None``.

    A match sets ``stop``; the copilot produces no draft.
    """
    haystack = _normalize(text)
    for phrase in _OPTOUT_KEYWORDS:
        if _normalize(phrase) in haystack:
            return phrase
    return None


def sentence_containing(text, keyword):
    """Return the sentence of ``text`` containing ``keyword`` (best effort).

    Used to cite the customer statement that triggered escalation. Splits on
    sentence punctuation/newlines; if no sentence clearly contains the keyword,
    the whole trimmed text is returned.
    """
    if not text or not keyword:
        return (text or "").strip()
    lowered = text.lower()
    keyword_l = keyword.lower()
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        if keyword_l in sentence.lower():
            return sentence.strip()
    return text.strip()


def _verbatim_quote(quote, source_text):
    """Return ``True`` when ``quote`` appears (normalized) inside ``source_text``."""
    q = _normalize(quote)
    return bool(q) and q in _normalize(source_text)


def classify_claim(kind, *, quote=None, source_text=None):
    """Map an LLM claim ``kind`` (+ optional verbatim ``quote``) to class + confidence.

    - ``statement`` -> ``customer_statement`` (``high`` when the quote is a
      verbatim substring of ``source_text``; ``medium`` for a faithful summary
      or a quote not actually present in the source).
    - ``inference`` -> ``ai_inference`` (``low`` by default: it is a model
      conclusion, not a direct customer statement).

    ``source_text`` is the contact's message the claim was extracted from. A
    ``quote`` is granted ``high`` confidence only when it is a verbatim
    substring of ``source_text``; a quote with no source to verify against (or
    one not actually present in the source) stays ``medium``, since provenance
    cannot be confirmed. Both use ``extraction_method = llm-structured``;
    classes are never merged.
    """
    if kind == STATEMENT:
        confidence = MEDIUM
        if (quote or "").strip() and source_text is not None and _verbatim_quote(
            quote, source_text
        ):
            confidence = HIGH
        return CUSTOMER_STATEMENT, confidence
    if kind == INFERENCE:
        return AI_INFERENCE, LOW
    raise InvalidEvidenceError(f"Unknown claim kind: {kind!r}")


def assert_valid_evidence(cls, *, confidence, extraction_method):
    """Raise ``InvalidEvidenceError`` unless the record's fields are canonical.

    This is the "never merge classes / never blur provenance" guard: the class
    must be exactly one of the four canonical classes, confidence one of
    high/medium/low, and the extraction method one of the three allowed values.
    """
    if cls not in EVIDENCE_CLASSES:
        raise InvalidEvidenceError(
            f"Unknown evidence class: {cls!r}; must be one of {EVIDENCE_CLASSES}"
        )
    if confidence not in CONFIDENCES:
        raise InvalidEvidenceError(
            f"Unknown confidence: {confidence!r}; must be one of {CONFIDENCES}"
        )
    if extraction_method not in EXTRACTION_METHODS:
        raise InvalidEvidenceError(
            f"Unknown extraction_method: {extraction_method!r}; "
            f"must be one of {EXTRACTION_METHODS}"
        )


def assert_valid_category(category):
    """Return ``category`` when it is ``None`` or a canonical category, else raise.

    ``None`` is the "unknown / not categorized" value: historical rows and
    uncategorized extractions are allowed through as ``None``, never coerced to
    a fabricated category.
    """
    if category is not None and category not in EVIDENCE_CATEGORIES:
        raise InvalidEvidenceError(
            f"Unknown evidence category: {category!r}; must be one of "
            f"{EVIDENCE_CATEGORIES} or None"
        )
    return category


# Function/question words stripped before paraphrase comparison so reworded
# questions compare on content words, not interrogative scaffolding. Tokens of
# length ≤ 2 are also dropped by ``_significant_tokens``.
_SKIP_WORDS = frozenset(
    """
    what which who whom whose when where why how
    does did doing are was were been being have has had having
    can could would should will shall may might must
    you your yours yourself they them their theirs themselves she her hers him his
    the and but not for from with about into over under
    this that these those there here
    please tell look like use using currently today already some any very much more most
    walk through describe share explain
    ne nasıl nedir neden nicin hangi kim kime kac
    veya ile icin bir biz bizim ben benim siz sizin sen senin onlar onlarin
    var yok lutfen hakkinda
    """.split()
)

# English + Turkish question words, matched whole-word on normalized text.
_QUESTION_WORD_RE = re.compile(
    r"\b(?:what|which|who|whom|whose|when|where|why|how|"
    r"ne|nasıl|nedir|neden|nicin|hangi|kim|kime|kac)\b"
)


def _significant_tokens(text):
    """Return the content words of ``text`` (normalized, stopwords removed)."""
    normalized = _normalize(text)
    words = re.findall(r"\w+", normalized, flags=re.UNICODE)
    return {w for w in words if len(w) > 2 and w not in _SKIP_WORDS}


def _tokens_match(a, b):
    """True when two tokens are equal or share a ≥4-char prefix.

    The prefix rule catches simple inflections (``process``/``processes``,
    ``weekly``/``week``, ``current``/``currently``) without a full stemmer.
    """
    if a == b:
        return True
    prefix = min(len(a), len(b))
    return prefix >= 4 and a[:prefix] == b[:prefix]


def is_paraphrase(a, b, *, threshold=0.6):
    """Return ``True`` when two texts are obvious rewordings of each other.

    Compares significant content words by overlap coefficient — the fraction of
    the shorter text's words matched in the longer. This catches reordered
    questions ("What does your process currently look like?" vs "Current
    process") while leaving a genuinely different question (a clarification
    about tooling) alone. True synonyms ("process" ≈ "workflow") are NOT
    handled: this is a deterministic, no-thesaurus check.
    """
    ta = _significant_tokens(a)
    tb = _significant_tokens(b)
    if not ta or not tb:
        return False
    shorter, longer = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    matched = sum(1 for x in shorter if any(_tokens_match(x, y) for y in longer))
    return matched / len(shorter) >= threshold


def _text_covers(item_n, other_text):
    """True when ``item_n`` is addressed by ``other_text`` (substring or paraphrase)."""
    other_n = _normalize(other_text)
    if not other_n:
        return False
    if item_n in other_n:
        return True
    return is_paraphrase(item_n, other_n)


def compute_missing_information(
    *, discovery_questions, required_evidence, asked_texts=None, evidence_texts=None
):
    """Return ordered, not-yet-covered playbook items (gap analysis).

    ``required_evidence`` ranks first (highest-value), then
    ``discovery_questions``, each preserving its configured order. An item is
    considered covered when a prior outbound question OR an already-extracted
    evidence claim addresses it (substring or obvious paraphrase), so the
    copilot neither repeats a question nor asks for information the customer
    already provided.
    """
    covered = list(asked_texts or []) + list(evidence_texts or [])
    missing = []
    for item in required_evidence or []:
        item_n = _normalize(item)
        if item_n and not any(_text_covers(item_n, t) for t in covered):
            missing.append(item)
    for item in discovery_questions or []:
        item_n = _normalize(item)
        if item_n and not any(_text_covers(item_n, t) for t in covered):
            missing.append(item)
    return missing


def top_question(missing):
    """Return the highest-value next question (first of the ranked list)."""
    return missing[0] if missing else None


def question_count(text):
    """Return the number of interrogative clauses in a draft.

    Counts English/Turkish question words plus trailing ``?`` marks, taking the
    larger. This catches multiple interrogative clauses that share a single
    question mark (``"What is your process and what does it cost?"``), which a
    bare ``?`` count would miss, while a single question with several objects
    (``"What is your name and title?"``) still counts as one.
    """
    normalized = _normalize(text)
    qwords = len(_QUESTION_WORD_RE.findall(normalized))
    qmarks = normalized.count("?")
    return max(qwords, qmarks)


def assert_single_question(text):
    """Raise ``InvalidEvidenceError`` unless the draft asks at most one question."""
    if question_count(text) > 1:
        raise InvalidEvidenceError("Draft asks more than one question.")


def is_repeat(draft, prior_texts):
    """Return ``True`` when ``draft`` duplicates a prior message (paraphrase-aware)."""
    d = _normalize(draft)
    if not d:
        return False
    return any(d == _normalize(t) or is_paraphrase(d, t) for t in (prior_texts or []))
