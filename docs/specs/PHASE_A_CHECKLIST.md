# Phase-A pass checklist

Spec: #17 (LinkedIn Daily Run Phase A, US31). Ticket: #25. Evidence is
recorded as a comment on the spec issue, never here.

This is the **manual** half of the Phase-A proof: two consecutive full Daily
Run passes, each passing all six criteria below. The automated half lives in
`tests/test_phase_a_checklist.py` — the same criteria asserted end-to-end
against the in-process fake client (8 tests, must be green before starting).

## Preconditions

- [ ] `python -m pytest tests/test_phase_a_checklist.py -q` — all green.
- [ ] Browser-backed proof available: `python -m pytest tests/test_browser_client.py -q`
      (real Chromium against the local mock messaging page; skipped when the
      browser stack is absent).
- [ ] Application running; Daily Run page (`src/ui/daily_run.py`) reachable.

## The six criteria — checked after every full run

1. **Zero duplicate sends.** Each approved draft produced exactly one
   outbound message; its status is `sent`; executing later runs sends
   nothing further.
2. **Conversation-to-prospect matching.** Every conversation the run saved
   belongs to a prospect matched by exact profile URL; unmatched
   conversations created no person, prospect, or draft.
3. **Interrupted run resumes safely.** After a crash mid-run, the audit trail
   holds a `daily_run_interrupted` row with the phase, reason, and time; the
   stuck run reads `stopped` (not corrupt); the next run completes.
4. **Uncertain delivery is never auto-retried.** A send whose read-back
   verification fails is marked `uncertain` and listed for operator decision;
   subsequent runs make no further send attempt for it.
5. **Copilot continuity.** Drafts are built from stored transcripts; one
   structured call per Idea bundles that Idea's conversations; the next run's
   call carries the previously staged draft forward (no repeated identical
   question).
6. **Dashboard metrics updated.** The Validation Dashboard's funnel and
   evidence counts reflect the run's saved conversations with no manual
   entry.

## Procedure

1. **Run #1.** Execute one full Daily Run. Verify all six criteria. Record
   the evidence (run output / page screenshot / audit rows) as a comment on
   spec issue #17. All six pass → checklist count = 1.
2. **Run #2.** Repeat. All six pass again → count = 2 → **Phase A is
   proven**; tick the US31 line on #17.
3. **Failure at any point.** Document the failing criterion and details on
   #17, **reset the count to 0**, fix, and restart from Run #1. Two
   *consecutive* passing runs are required; one pass plus one failure never
   counts.

## Sign-off (recorded on #17, not here)

| Run | Date | Criteria 1-6 | Evidence link | Count after |
|-----|------|--------------|---------------|-------------|
| 1   |      |              |               |             |
| 2   |      |              |               |             |
