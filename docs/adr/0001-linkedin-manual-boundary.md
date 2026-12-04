# ADR-001 — LinkedIn Manual Boundary

**Status:** Superseded by ADR-003 (`0003-linkedin-staged-boundary.md`) on 2026-12-04 —
the absolute "never automate" rule is replaced by the staged boundary. The
acceptance gate, data-provenance rules, and API feasibility findings below remain
in force unless a later ADR says otherwise.
**Date:** 2026-11-20

## Context

The product generates LinkedIn connection-request notes and follow-up messages and
wants to track outreach outcomes. The account is a standard LinkedIn Premium
personal account (not Sales Navigator/Recruiter). LinkedIn's user agreement and
automation policies restrict automated access. The risk of account restriction is a
product-level concern, not just a compliance checkbox.

References:
- https://www.linkedin.com/legal/user-agreement
- https://www.linkedin.com/help/linkedin/answer/a563153
- https://www.linkedin.com/help/linkedin/answer/a551527
- https://www.linkedin.com/help/billing/answer/a1341387/
- https://www.linkedin.com/help/linkedin/answer/a1339364

## Decision

The application is a **manual-workflow copilot** for LinkedIn. It must **never**
perform any automated LinkedIn action. The boundary is architectural, not
advisory.

### Prohibited (must not be implemented)

- LinkedIn scraping or automated profile extraction.
- Selenium/Playwright/Puppeteer or any browser-driven LinkedIn automation.
- Browser extensions that scrape or automate LinkedIn.
- Automated LinkedIn searches.
- Automated connection invitations or messages.
- Unauthorized LinkedIn API access; unofficial cookie/session access.
- Login/session sharing or extraction.
- Proxy rotation or any limit-evasion mechanism.
- InMail messaging.
- Contacting unaccepted connections via another channel to bypass the connection
  requirement.
- Any claim that a specific invitation rate is guaranteed safe.
- Treating a third-party vendor's offer as sufficient to make an integration allowed.

Note: using Playwright to test our **own local application** is acceptable; using it
against LinkedIn is not.

### Permitted (manual, human-operated)

- Discover companies from authorized research sources (search APIs).
- Store user-entered or legitimately-sourced prospect information.
- Generate invitation notes and message drafts.
- Copy-to-clipboard.
- Display user-provided profile references.
- Let the user record: "invitation sent", "accepted", "message delivered".
- Analyze message text/summaries the user deliberately provides, with privacy
  safeguards.
- Remind the user to review a conversation.
- Optional import of the user's own LinkedIn data export, with privacy review.

## Consequences

### Acceptance gate (the core invariant)

The invitation note is the **only** permitted pre-acceptance outreach, sent manually.

A contact may enter post-acceptance messaging only when **all** of:

1. a personalized invitation was recorded as sent;
2. the invitation note is non-empty;
3. acceptance was manually verified (recording who, when, and method);
4. the contact is not blocked/opted-out/disconnected/archived.

A reply to the invitation note is **not** acceptance (LinkedIn allows replies before
accepting). Acceptance is never inferred from reply presence, message visibility,
elapsed time, or AI prediction. Existing connections lacking a recorded personalized
invitation go to `REVIEW_REQUIRED`, never bypassing the rule.

This invariant is enforced in `domain/connection_state.py` and
`services/connection_service.py`, not the UI.

### Data provenance

Prospect contact data comes only from user entry, permitted enrichment (Hunter.io),
or the user's own LinkedIn export. The model never fabricates names, titles, or
emails.

## LinkedIn synchronization feasibility (verified 2026-11-20)

The product requirement to auto-sync connection status and 1:1 conversations is not
served by any officially authorized API on a standard LinkedIn Premium account:

- **Consumer self-serve** (Sign in with LinkedIn, Verified on LinkedIn, Share on
  LinkedIn, Plugins) exposes no connections or messaging.
- **Messaging API** requires Marketing Developer Platform partnership and targets
  sponsored/organizational messaging, not a member's own 1:1 inbox.
- **Sales Navigator Sync Services** require CRM Sync in a Sales Navigator contract
  and only enrich CRM records; they do not sync conversation or connection state.
- **Compliance API** is for regulated-organization archiving, not applicable here.

Consequence: compliant automatic sync is unavailable. The manual boundary below
remains the only compliant mechanism; user-initiated CSV/export import (already
permitted) is the realistic data path. No connector is implemented until approved.
(At the time of this decision — later superseded in part by ADR-003's staged
boundary.)

## Scope

- Positive outcome: a safe, manual outreach workflow with honest state tracking.
- Negative outcome (explicitly avoided): any capability that automates LinkedIn,
  which could restrict the account and violates the product's customer-discovery
  purpose.
