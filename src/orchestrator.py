import json
import os
import sqlite3
from pathlib import Path
from typing import TypedDict

from dotenv import load_dotenv
from langgraph.graph import StateGraph, END
from langgraph.checkpoint.sqlite import SqliteSaver

from config import ConfigError, get_chat_model
from logging_config import get_logger, redact

from storage.db import connect
from domain.dedup import extract_domain, normalize_name, email_domain
from storage.ids import now_iso
from storage.repositories.organizations import (
    list_names_and_domains,
    upsert_organization,
)
from storage.repositories.people import upsert_person

from schemas import (
    CompanyCandidateList,
    CompanyResearch,
    LeadAnalysis,
    ContactResearch,
    EmailDraft,
)
from research import (
    search_target_companies,
    search_company,
    search_contact,
    format_search_results,
    get_source_urls,
)
from hunter import enrich_email
from prompts import (
    DISCOVERY_PROMPT,
    QUALIFICATION_PROMPT,
    RESEARCHER_PROMPT,
    ANALYST_PROMPT,
    CONTACT_RESEARCHER_PROMPT,
    COPYWRITER_PROMPT,
)


BASE_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = BASE_DIR / ".env"
DB_FILE = BASE_DIR / "state.db"

load_dotenv(ENV_FILE)

# Notion is optional (ADR-002). The one-time import reads these; the runtime
# system of record is SQLite.
NOTION_TOKEN = os.getenv("NOTION_TOKEN")
NOTION_DATABASE_ID = os.getenv("NOTION_DATABASE_ID")

logger = get_logger(__name__)

# The model is constructed lazily so importing this module never requires
# ``DEEPSEEK_API_KEY``. Call ``get_llm()`` from graph nodes instead.
llm = None


def get_llm():
    """Return the shared chat model, building it on first use.

    Raises ``ConfigError`` when ``DEEPSEEK_API_KEY`` is missing, which callers
    surface as an actionable configuration error rather than a traceback.
    """
    global llm
    if llm is None:
        llm = get_chat_model()
    return llm


# Companies with a fit_score at or above this value are considered qualified.
QUALIFIED_SCORE = 6
MAX_COMPANIES = 12

DEFAULT_PROFILE = """
B2B operational consulting.
Ideal customers are manufacturing or logistics companies with approximately
20–150 employees showing growth, hiring, expansion, supply-chain activity,
new leadership, increased capacity or operational transformation.
Prioritize recent, verifiable signals indicating potential consulting need.
""".strip()


class AgentState(TypedDict, total=False):
    """State shared across the lead-processing graph."""

    target_profile: str
    target_company: str
    research_data: str
    source_urls: list[str]
    company_research: dict
    analysis: dict
    contact: dict
    draft_email: dict
    human_feedback: str
    approved: bool
    crm_page_id: str
    final_status: str


def _json(data):
    """Serialize structured state for LLM prompts."""
    return json.dumps(
        data or {},
        ensure_ascii=False,
        indent=2,
    )


def _clean_companies(companies):
    """Remove duplicate or empty company names."""
    seen = set()
    result = []

    for company in companies or []:
        company = company.strip() if company else ""

        if not company:
            continue

        key = company.lower()

        if key not in seen:
            seen.add(key)
            result.append(company)

    return result[:MAX_COMPANIES]


def _clean_candidates(candidates, limit=25):
    """Deduplicate candidate companies by name."""
    seen = set()
    result = []

    for candidate in candidates or []:
        name = (candidate.company_name or "").strip()

        if not name:
            continue

        key = name.lower()

        if key not in seen:
            seen.add(key)
            result.append(candidate)

    return result[:limit]


def get_existing_crm_companies(db_path=None):
    """Return (names, domains) already present in the local SQLite CRM."""
    conn = connect(db_path)
    try:
        return list_names_and_domains(conn)
    finally:
        conn.close()


def _filter_existing(candidates, existing_names, existing_domains):
    """Split candidates into new (kept) and already-in-CRM (excluded).

    An exact normalized name match is the primary duplicate signal; a domain
    match is a secondary check that catches renames and alternate spellings.
    """
    existing = {
        normalize_name(name)
        for name in existing_names
    }

    kept = []
    excluded = []

    for candidate in candidates:
        name_key = normalize_name(candidate.company_name)
        domain = extract_domain(candidate.website) if candidate.website else ""

        if (
            (name_key and name_key in existing)
            or (domain and domain in existing_domains)
        ):
            excluded.append(candidate.company_name)
        else:
            kept.append(candidate)

    return kept, excluded


def generate_leads(target_profile):
    """Discover candidates via Tavily, filter out CRM duplicates, then qualify."""
    profile = target_profile.strip() or DEFAULT_PROFILE

    # Load existing CRM companies once. If we can't read them, fail safe (skip
    # the batch) so we never risk surfacing a company already in the CRM.
    try:
        existing_names, existing_domains = get_existing_crm_companies()
    except Exception as e:
        logger.error(
            f"CRM lookup failed: {type(e).__name__}: {e} — "
            "skipping batch (fail-safe)."
        )
        return []

    existing_set = {
        normalize_name(name)
        for name in existing_names
    }

    logger.info(f"Existing CRM companies loaded: {len(existing_names)}")

    logger.info("Master Agent: Discovering candidate companies via Tavily...")

    results = search_target_companies(
        profile,
        max_results_per_query=8,
    )

    context = format_search_results(
        results,
        max_chars=40000,
    )

    if not context.strip():
        logger.warning("Master Agent: no search results found.")
        return []

    try:
        discovered = get_llm().with_structured_output(
            CompanyCandidateList
        ).invoke(
            DISCOVERY_PROMPT.format(
                target_profile=profile,
                search_results=context,
            )
        )

        candidates = _clean_candidates(
            discovered.candidates,
            limit=25,
        )

    except ConfigError:
        raise
    except Exception as e:
        logger.error(f"Discovery error: {redact(e)}")
        return []

    logger.info(f"Discovery candidates: {len(candidates)}")

    if not candidates:
        logger.warning("Master Agent: no candidates discovered.")
        return []

    candidates, excluded = _filter_existing(
        candidates,
        existing_names,
        existing_domains,
    )

    if excluded:
        preview = ", ".join(excluded[:5])
        suffix = "..." if len(excluded) > 5 else ""
        logger.info(
            f"Excluded as existing ({len(excluded)}): {preview}{suffix}"
        )

    if not candidates:
        logger.info("Master Agent: all candidates already exist in CRM.")
        return []

    logger.info(f"Candidates sent for qualification: {len(candidates)}")

    try:
        qualified = get_llm().with_structured_output(
            CompanyCandidateList
        ).invoke(
            QUALIFICATION_PROMPT.format(
                target_profile=profile,
                candidates=_json(
                    [candidate.model_dump() for candidate in candidates]
                ),
            )
        )

        companies = [
            candidate.company_name
            for candidate in qualified.candidates
        ]

    except ConfigError:
        raise
    except Exception as e:
        logger.error(f"Qualification error: {redact(e)}")
        companies = [
            candidate.company_name
            for candidate in candidates[:10]
        ]

    companies = _clean_companies(companies)

    # Final safety check: never return a company already in the CRM.
    companies = [
        company
        for company in companies
        if normalize_name(company) not in existing_set
    ]

    logger.info(f"Qualified companies: {len(companies)}")
    return companies


def researcher_node(state):
    """Collect multi-source evidence and create structured company research."""
    company = state["target_company"]
    profile = state.get("target_profile") or DEFAULT_PROFILE

    results = search_company(
        company,
        max_results_per_query=4,
    )

    context = format_search_results(
        results,
        max_chars=18000,
    )

    if not context:
        context = f"No reliable search results were found for {company}."

    try:
        research = get_llm().with_structured_output(
            CompanyResearch
        ).invoke(
            RESEARCHER_PROMPT.format(
                company=company,
                target_profile=profile,
                research_context=context,
            )
        )

        structured = research.model_dump()

    except ConfigError:
        raise
    except Exception as e:
        logger.error(f"Research error for {company}: {redact(e)}")

        structured = CompanyResearch(
            company_name=company,
            company_summary="Research synthesis failed.",
            evidence_quality="low",
        ).model_dump()

    return {
        "research_data": context,
        "source_urls": get_source_urls(results),
        "company_research": structured,
    }


def analyst_node(state):
    """Score the company against ICP, need, recency and signal strength."""
    company = state["target_company"]
    profile = state.get("target_profile") or DEFAULT_PROFILE

    try:
        result = get_llm().with_structured_output(
            LeadAnalysis
        ).invoke(
            ANALYST_PROMPT.format(
                company=company,
                target_profile=profile,
                company_research=_json(
                    state.get("company_research")
                ),
                raw_evidence=state.get(
                    "research_data",
                    "",
                )[:12000],
            )
        )

    except ConfigError:
        raise
    except Exception as e:
        logger.error(f"Analysis error for {company}: {redact(e)}")

        result = LeadAnalysis(
            company_name=company,
            fit_score=0,
            icp_score=0,
            business_need_score=0,
            recency_score=0,
            signal_strength_score=0,
            signal="Insufficient evidence",
            rationale="Lead analysis failed.",
            signal_category="unknown",
            confidence="low",
        )

    return {
        "analysis": result.model_dump()
    }


def _hunter_enrich(state):
    """Derive a company domain and enrich with Hunter if configured."""
    research = state.get("company_research") or {}
    domain = extract_domain(research.get("website"))

    if not domain:
        for url in state.get("source_urls") or []:
            domain = extract_domain(url)
            if domain:
                break

    if not domain:
        return None

    return enrich_email(domain)


def contact_researcher_node(state):
    """Find a relevant decision-maker using public evidence."""
    company = state["target_company"]

    results = search_contact(
        company,
        analysis=state.get("analysis") or {},
        max_results_per_query=3,
    )

    context = format_search_results(
        results,
        max_chars=12000,
    )

    if not context:
        context = "No reliable public contact information was found."

    try:
        result = get_llm().with_structured_output(
            ContactResearch
        ).invoke(
            CONTACT_RESEARCHER_PROMPT.format(
                company=company,
                target_profile=(
                    state.get("target_profile")
                    or DEFAULT_PROFILE
                ),
                analysis=_json(
                    state.get("analysis")
                ),
                research_context=context,
            )
        )

    except ConfigError:
        raise
    except Exception as e:
        logger.error(f"Contact research error for {company}: {redact(e)}")

        result = ContactResearch(
            rationale="No verified contact was found.",
            confidence="low",
        )

    contact = result.model_dump()

    # Hunter email enrichment as an additional verified-email provider.
    hunter = _hunter_enrich(state)

    if hunter:
        if hunter.get("contact_email"):
            contact["contact_email"] = hunter["contact_email"]
            contact["email_source"] = hunter.get("email_source", "hunter")
            contact["provider"] = "hunter"

        if hunter.get("contact_name") and not contact.get("contact_name"):
            contact["contact_name"] = hunter["contact_name"]

        if hunter.get("title") and not contact.get("title"):
            contact["title"] = hunter["title"]

        logger.info(
            f"Hunter: enriched contact for {company} "
            f"({hunter.get('contact_email') or 'no email'})"
        )
    else:
        logger.info(f"Hunter: no enrichment available for {company}")

    return {
        "contact": contact
    }


def copywriter_node(state):
    """Generate or revise the personalized outbound email."""
    logger.info(
        f"Copywriter Agent: Drafting email for "
        f"{state.get('target_company', 'Unknown')}..."
    )
    
    existing_draft = state.get("draft_email") or {}
    feedback = state.get("human_feedback", "").strip()

    # Use explicit prose instead of an empty dict so the model writes a fresh
    # draft rather than hallucinating content.
    draft_text = "No existing draft. Write a new email from scratch."
    if existing_draft.get("body"):
        draft_text = f"Subject: {existing_draft.get('subject', '')}\nBody: {existing_draft.get('body', '')}"

    feedback_text = feedback if feedback else "No feedback. Write the initial draft."

    try:
        result = get_llm().with_structured_output(
            EmailDraft
        ).invoke(
            COPYWRITER_PROMPT.format(
                company=state["target_company"],
                target_profile=(
                    state.get("target_profile")
                    or DEFAULT_PROFILE
                ),
                analysis=_json(state.get("analysis")),
                contact=_json(state.get("contact")),
                company_research=_json(state.get("company_research")),
                existing_draft=draft_text,
                human_feedback=feedback_text,
            )
        )

    except ConfigError:
        raise
    except Exception as e:
        logger.error(f"Copywriter error: {redact(e)}")
        analysis = state.get("analysis") or {}
        signal = analysis.get("signal", "a recent operational development")

        result = EmailDraft(
            subject=f"Operational opportunity at {state['target_company']}",
            body=(
                f"Hello,\n\n"
                f"I came across {state['target_company']} while researching the market and noticed {signal.lower()}.\n\n"
                f"This may create an opportunity to improve operational efficiency as the business scales. I'd be happy to share a few relevant observations.\n\n"
                f"Best,"
            ),
        )

    return {
        "draft_email": result.model_dump(),
        "human_feedback": "",
    }



def crm_node(state, db_path=None):
    """Persist an approved lead to the local SQLite CRM (organizations + people)."""
    logger.info(
        f"CRM Agent: Saving {state.get('target_company')} to database..."
    )

    analysis = state.get("analysis") or {}
    company_name = analysis.get("company_name") or state.get("target_company") or "Unknown"
    research = state.get("company_research") or {}
    contact = state.get("contact") or {}
    source_urls = state.get("source_urls") or []

    domain = extract_domain(research.get("website"))
    if not domain and contact.get("contact_email"):
        domain = email_domain(contact["contact_email"])

    source_url = source_urls[0] if source_urls else None
    retrieved_at = now_iso()

    conn = connect(db_path)
    try:
        org_id, _ = upsert_organization(
            conn,
            name=company_name,
            domain=domain or None,
            website=research.get("website"),
            industry=research.get("industry"),
            size_range=research.get("company_size"),
            geography=research.get("geography"),
            source_url=source_url,
            retrieved_at=retrieved_at,
        )

        if contact.get("contact_name"):
            upsert_person(
                conn,
                name=contact["contact_name"],
                organization_id=org_id,
                title=contact.get("title"),
                email=contact.get("contact_email"),
                email_source=contact.get("email_source"),
                confidence=contact.get("confidence", "low"),
                source_url=source_url,
                retrieved_at=retrieved_at,
            )

        conn.commit()
        return {"final_status": "Saved to CRM", "organization_id": org_id}

    except Exception as e:
        conn.rollback()
        logger.error(f"CRM error: {redact(e)}")
        return {"final_status": f"CRM save failed: {e}"}

    finally:
        conn.close()


def route_after_analysis(state):
    """Route qualified leads to contact research."""
    analysis = state.get("analysis") or {}
    score = analysis.get("fit_score", 0)

    if score >= QUALIFIED_SCORE:
        return "ContactResearcher"

    # Leads below the threshold stop here; nothing is written to the CRM.
    return END

def route_after_human(state):
    """Return to the copywriter when feedback exists; otherwise end the run."""
    feedback = state.get(
        "human_feedback",
        "",
    )

    if feedback.strip():
        return "Copywriter"

    # Stop here; the CRM write is a manual action in the UI after approval.
    return END


workflow = StateGraph(AgentState)

workflow.add_node(
    "Researcher",
    researcher_node,
)

workflow.add_node(
    "Analyst",
    analyst_node,
)

workflow.add_node(
    "ContactResearcher",
    contact_researcher_node,
)

workflow.add_node(
    "Copywriter",
    copywriter_node,
)

workflow.add_node(
    "Human_Approval",
    lambda state: state,
)

workflow.add_node(
    "CRM_Updater",
    crm_node,
)

workflow.set_entry_point("Researcher")

workflow.add_edge(
    "Researcher",
    "Analyst",
)

workflow.add_conditional_edges(
    "Analyst",
    route_after_analysis,
    {
        "ContactResearcher": "ContactResearcher",
        END: END,
    },
)

workflow.add_edge(
    "ContactResearcher",
    "Copywriter",
)

workflow.add_edge(
    "Copywriter",
    "Human_Approval",
)

workflow.add_conditional_edges(
    "Human_Approval",
    route_after_human,
    {
        "Copywriter": "Copywriter",
        END: END,
    },
)

workflow.add_edge(
    "CRM_Updater",
    END,
)


connection = sqlite3.connect(
    DB_FILE,
    check_same_thread=False,
)

checkpointer = SqliteSaver(connection)

# Interrupt before Human_Approval so nothing reaches the CRM or email until a
# human explicitly approves the lead in the UI.
app = workflow.compile(
    checkpointer=checkpointer,
    interrupt_before=["Human_Approval"],
)
