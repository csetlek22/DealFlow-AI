-- T7 (issue #13): evidence.category — an orthogonal bucketing on top of class.
--
-- `class` stays the provenance-of-truth (customer_statement vs ai_inference vs
-- external_research vs unverified_hypothesis); `category` labels *what* a claim
-- is about (problem / existing_solution / workflow_cost / commercial_signal /
-- other). Existing rows get a NULL category, meaning "unknown, not categorized"
-- — never fabricated. The canonical set is enforced in the domain layer, like
-- `class`, not via a DB CHECK.
ALTER TABLE evidence ADD COLUMN category TEXT;
