from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class CompanyCandidate(BaseModel):
    """A real company candidate extracted from web search results."""

    company_name: str
    website: str | None = None
    evidence: str = ""
    source_url: str = ""


class CompanyCandidateList(BaseModel):
    """Candidate companies discovered via web search."""

    candidates: list[CompanyCandidate] = Field(
        default_factory=list
    )


class CompanyResearch(BaseModel):
    """Structured evidence collected about a company."""

    company_name: str
    website: str | None = None

    industry: str | None = None
    business_model: str | None = None
    geography: str | None = None
    company_size: str | None = None

    company_summary: str

    recent_events: list[str] = Field(
        default_factory=list
    )

    hiring_signals: list[str] = Field(
        default_factory=list
    )

    leadership_signals: list[str] = Field(
        default_factory=list
    )

    operational_signals: list[str] = Field(
        default_factory=list
    )

    buying_signals: list[str] = Field(
        default_factory=list
    )

    key_evidence: list[str] = Field(
        default_factory=list
    )

    evidence_quality: Literal[
        "high",
        "medium",
        "low",
    ] = "low"


class LeadAnalysis(BaseModel):
    """ICP qualification and business-signal analysis."""

    company_name: str

    fit_score: int = Field(
        ge=0,
        le=10,
    )

    icp_score: int = Field(
        ge=0,
        le=3,
    )

    business_need_score: int = Field(
        ge=0,
        le=3,
    )

    recency_score: int = Field(
        ge=0,
        le=2,
    )

    signal_strength_score: int = Field(
        ge=0,
        le=2,
    )

    signal: str
    rationale: str
    signal_category: str

    evidence: list[str] = Field(
        default_factory=list
    )

    confidence: Literal[
        "high",
        "medium",
        "low",
    ] = "low"


class ContactResearch(BaseModel):
    """Verified decision-maker information from public sources."""

    contact_name: str | None = None
    title: str | None = None
    contact_email: str | None = None
    email_source: str | None = None
    provider: str | None = None
    evidence: str = ""

    rationale: str = ""

    confidence: Literal[
        "high",
        "medium",
        "low",
    ] = "low"


class EmailDraft(BaseModel):
    """Personalized outbound email."""

    subject: str
    body: str


class InviteNote(BaseModel):
    """A personalized LinkedIn connection-request note draft (T3)."""

    note: str


class PlaybookConfig(BaseModel):
    """Configuration describing how to discover, qualify, and converse for one idea.

    Fields are intentionally optional with safe defaults: a playbook is editable
    configuration data, not validated business logic. ``problem_hypothesis``
    captures the customer's problem; the idea's own ``hypothesis`` is a separate
    field on the idea row.
    """

    model_config = ConfigDict(extra="forbid")

    target_industries: list[str] = Field(default_factory=list)
    job_titles: list[str] = Field(default_factory=list)
    company_size: str = ""
    geography: str = ""
    problem_hypothesis: str = ""
    qualification_criteria: list[str] = Field(default_factory=list)
    discovery_questions: list[str] = Field(default_factory=list)
    required_evidence: list[str] = Field(default_factory=list)
    invitation_guidelines: str = ""
    invitation_note_max_chars: int = Field(default=200, ge=1, le=200)
    language: Literal["en", "tr"] = "en"
    tone: str = ""
    disqualification_criteria: list[str] = Field(default_factory=list)
    success_criteria: list[str] = Field(default_factory=list)


class ExtractedClaim(BaseModel):
    """A single claim the copilot's LLM extracts from a customer message (T6).

    ``kind`` distinguishes a direct ``statement`` from a model-drawn
    ``inference``; the deterministic layer maps ``kind`` to an evidence class
    (never merged). ``quote`` holds the verbatim customer words when present,
    and ``supports_hypothesis`` is an optional signal that the claim supports
    (``True``), contradicts (``False``), or leaves undetermined (``None``) the
    idea's problem hypothesis.
    """

    text: str
    kind: Literal["statement", "inference"] = "statement"
    quote: str | None = None
    supports_hypothesis: bool | None = None
    category: Literal[
        "problem",
        "existing_solution",
        "workflow_cost",
        "commercial_signal",
        "other",
    ] | None = None


class EvidenceExtraction(BaseModel):
    """Structured evidence extraction result (the LLM never emits control flow)."""

    claims: list[ExtractedClaim] = Field(default_factory=list)


class NextQuestion(BaseModel):
    """A single, concise next discovery question drafted by the LLM (T6)."""

    question: str


class PersonReplyDraft(BaseModel):
    """One contact's proposed next message from the per-Idea batch call (T20).

    ``prospect_id`` must echo an id the prompt supplied for this Idea's
    conversations; a blank ``message`` means the model judged no message
    warranted (the contact is simply omitted from staging).
    """

    prospect_id: str
    message: str = ""


class IdeaReplyDrafts(BaseModel):
    """Structured output of one per-Idea reply-drafting call (T20).

    The whole batch must parse before anything is staged: a malformed response
    stages nothing and is reported, never partially applied.
    """

    drafts: list[PersonReplyDraft] = Field(default_factory=list)


class ConversationClassification(BaseModel):
    """Structured output of the conversation-idea classification call (T2).

    The LLM picks the best-matching idea from the active ideas presented in
    the prompt, or returns ``idea_id = null`` when no idea fits.
    """

    idea_id: str | None = None
