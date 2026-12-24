# Evidence Model

How the system represents everything it "knows" about a prospect and an idea,
without ever conflating fact, inference, and hypothesis.

## Principle

Nothing enters the CRM as an undifferentiated "fact". Every claim is a row with a
**class**, a **source**, a **confidence**, and an **extraction method**. The
Validation Dashboard and idea comparison read these classes separately.

## Classes

| Class | Definition | Typical source | Default confidence |
| --- | --- | --- | --- |
| `customer_statement` | What the contact directly said (quote or faithful summary). | conversation event id | `high` (if verbatim) else `medium` |
| `ai_inference` | A conclusion the model drew. | LLM extraction | `medium`/`low` |
| `external_research` | A finding from public web sources. | URL + retrieval time | `medium`/`low` |
| `unverified_hypothesis` | A playbook hypothesis not yet supported. | `playbook:<version>` | `low` (by definition unverified) |

## Fields

```
class, claim, source, confidence, extraction_method, supports_hypothesis, category, created_at
```

- `source` is a URL, a `conversation_event.id`, or `playbook:<version>`.
- `extraction_method` ∈ {`human`, `llm-structured`, `search`}.
- `supports_hypothesis` ∈ {1, 0, null}: null = not yet determinable (unverified).
- `category` ∈ {`problem`, `existing_solution`, `workflow_cost`,
  `commercial_signal`, `other`} or null = unknown/uncategorized. `category` is an
  orthogonal bucketing on top of `class`; it labels *what* a claim is about, while
  `class` keeps the provenance-of-truth. Historical rows and uncategorized
  extractions stay null — never fabricated into a category.

## Rules

- **Never invent**: no fabricated statistics, costs, titles, or market claims. If the
  source does not state it, the field is absent.
- **Never merge classes**: a single "fact" field must not blend a customer quote with
  an inference.
- **Confidence reflects reliability of the source**, not model self-assurance.
- **AI vs human authorship is explicit** (in `conversation_event.authored_by` and
  `evidence.extraction_method`).

## Storage

`evidence` table (see DATA_MODEL). Extracted problems, workflow volume, existing
solutions, reported time/cost impact, decision-maker role, and budget/WTP signals
are stored as individual evidence rows with the relevant class, **not** as opaque
columns on the prospect.

## Validation view

The dashboard aggregates by class and category:

- `customer_statement` count vs `ai_inference` count (honesty indicator)
- `unverified_hypothesis` list (unanswered hypotheses)
- per-prospect and per-idea `supports_hypothesis` tallies (with denominators)
- `category` tallies for recurring problems, existing solutions, workflow costs,
  and commercial signals — counted from `customer_statement` rows only, so an
  AI inference is never presented as a verified customer statement

## Acceptance criteria

- AI extraction preserves provenance + class + confidence + method.
- No field combines two classes.
- An absent source is recorded as absent, not inferred.
