"""Seed definitions for the seven initial idea/playbook pairs (D1).

These are *initial hypotheses*, not validated customer facts. Only the fields
the seed actually provides are populated; every other playbook field keeps its
safe default and remains editable.
"""

SEED_PLAYBOOKS = [
    {
        "name": "Industrial Quote OS",
        "hypothesis": "manual RFQ processing and product matching",
        "target_industries": ["industrial distributors"],
        "job_titles": ["sales managers"],
    },
    {
        "name": "Freight RFQ OS",
        "hypothesis": "manual quote preparation",
        "target_industries": ["freight forwarders"],
        "job_titles": ["pricing/operations managers"],
    },
    {
        "name": "Supplier Data Network",
        "hypothesis": "supplier data collection and validation",
        "target_industries": [],
        "job_titles": ["procurement and supplier quality teams"],
    },
    {
        "name": "Recruitment Operations OS",
        "hypothesis": "candidate coordination and ATS workflows",
        "target_industries": ["boutique recruitment agencies"],
        "job_titles": ["founders/managing partners"],
    },
    {
        "name": "Compliance Data Network",
        "hypothesis": "supplier and regulatory data quality",
        "target_industries": [],
        "job_titles": ["compliance/sustainability managers"],
    },
    {
        "name": "Multi-location Operations OS",
        "hypothesis": "cross-location coordination",
        "target_industries": ["multi-location businesses"],
        "job_titles": ["regional/operations managers"],
    },
    {
        "name": "Vertical Lead-to-Revenue OS",
        "hypothesis": "lead follow-up and CRM gaps",
        "target_industries": ["B2B service companies"],
        "job_titles": ["founders/sales leaders"],
    },
]


def playbook_fields(spec):
    """Return the PlaybookConfig fields a seed spec actually provides (D1).

    Unspecified fields keep their safe defaults and remain editable. This is the
    single mapping from a seed spec to a playbook config, shared by seeding and
    the Ideas UI template picker.
    """
    return {
        "target_industries": spec["target_industries"],
        "job_titles": spec["job_titles"],
        "problem_hypothesis": spec["hypothesis"],
    }
