# Homework 4 Progress — Human Trace Review & Failure Taxonomy

- **Branch:** `homework-4` (target PR: `unmeshmali25/cartwheel-homeworks:main`)
- **Trace Source:** Live Langfuse (`http://localhost:3000`) — 310 `support-*` turn traces grouped by `cartwheel.session_id` into 250 independent HW3 conversations.
- **Part C (Raindrop Workshop):** Pending decision (optional).

## Checklist of Deliverables

### Part A — Custom Review Interface (`analysis/review_app/`)
- [x] Inspected 5–10 live Langfuse `support-*` traces and documented trace fields & UI gaps.
- [x] Built custom review app under `analysis/review_app/` (`loader.py`, `server.py`, `index.html`):
  - Session-grouped multi-turn view (`cartwheel.session_id`) with Turn 1/2 dividers & Langfuse permalinks.
  - Separated intermediate agent planning narration from final user-facing reply.
  - Dedicated Policy Retrieval cards (`search_help_center` & `get_policy`) + `ok: false` tool error pills.
  - Inline highlight-to-annotate + aligned margin notes + trace-level omission notes + one-click **"No failure observed"**.
  - Dedicated **Taxonomy** view, **Structured Labeling** view (syncing to `analysis/state/labels/<mode>.jsonl` + Langfuse numeric scores), and **Progress & Map** view (batch tracker, AI suggestion queue preserving rejected suggestions + reasons, 2D PCA cluster map).
- [ ] Write `analysis/report/interface_comparison.md` (1 retained, 1 changed, 1 remaining limitation).

### Part B — Open-Code ≥ 100 Distinct Traces (4 Non-Overlapping Batches)
- [x] **Batch 1 (30):** 15 uniformly sampled + 15 cluster representatives (`30/30` — 3 failure notes, 27 `no_failure`).
- [x] **Batch 2 (30):** Stratified across `intent` (`30/30` — 12 notes, 18 `no_failure`; 4 each for `cancellation`, `escalation`, `order_status`, `policy_question`, `product_search`, `refund`; 3 each for `dispute`, `out_of_scope`).
- [ ] **Batch 3 (25):** Retrieved via depth searches for candidate modes & close negatives (`0/25`).
- [ ] **Batch 4 (15):** Uniformly sampled *after* drafting the taxonomy to test stability (`0/15`).
- [ ] `analysis/state/sample_manifest.json` & `analysis/state/annotations.json` committed.

### Part C (Optional) — Raindrop Workshop
- [ ] Decide whether to include or skip (`analysis/report/workshop_notes.md`).

### Part D — Failure Taxonomy (5–8 Binary Modes) & Search Check
- [ ] Group open codes into 5–8 binary modes (`snake_case`, binary definition, ≥3 positives, ≥3 close negatives, originating human annotations, boundary vs. nearest mode, evaluator type, `SPEC.md` requirement ref).
- [ ] Compare against published AgentDebug taxonomy.
- [ ] Search for additional instances of ≥1 confirmed mode; human reviews all returned traces and records accept/reject (≥1 rejected suggestion preserved in `analysis/state/suggestions.json`).
- [ ] Document ≥1 taxonomy revision.
- [ ] Commit `analysis/state/patterns.json` and `analysis/state/suggestions.json` (plus any `SPEC.md` revision if warranted).

### Part E — Apply Final Taxonomy & Summarize
- [ ] Apply every final mode to every reviewed trace (present/absent) → synced to Langfuse scores + `analysis/state/labels/<mode>.jsonl`.
- [ ] Report sample fractions (not prevalence estimates) and new modes found in final 15 traces.
- [ ] Write `analysis/report/review_summary.md`.
- [ ] Record ≤5 min continuous screen recording driving `analysis/review_app/` and repo (student-recorded).
