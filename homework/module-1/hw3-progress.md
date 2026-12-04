# Homework 3 progress

Interactive walkthrough of `homework/module-1/hw3.md`.
HW2 video deferred; HW2 endpoints + cartwheel.* spans already implemented (no reference patch).

## Deliverables checklist

- [x] `scenarios/pilot_scenarios.jsonl` (30; validated; Step 4 sample reviewed & approved)
- [x] `scenarios/pilot-results.jsonl` (30/30 completed on `gpt-4o-mini`; all 30 traces in Langfuse)
- [x] `scenarios/pilot_review.jsonl` (14 reviewed, 6 confirmed failures)
- [x] `scenarios/support_scenarios.jsonl` (175 coverage + 75 challenge; `--final` validated)
- [x] `scenarios/support_review.jsonl` (15 reviewed: 14 accept, 1 revise on `support-0027`)
- [x] `scenarios/monitoring_scenarios.jsonl` (50 selected: 35 coverage + 15 challenge, all 3 roles & 8 intents)
- [x] `scenarios/final-results.jsonl` (250/250 completed on `gpt-4o-mini` in 19m16s)
- [x] `reports/smoke-output.txt` (ClickHouse smoke report; all 10 tools fired, 11 escalations, 12 permission denials)
- [x] `traces/support_traces.json` (310 traces for 250/250 unique `support-*` scenarios)
- [ ] Video (student records)

## Concepts (Step 1)

- **Scenario** — planned request + extra metadata from DB/policies (not from the model).
- **Trace** — recorded run (conversation, model calls, tools) in Langfuse.
- **Dimension** — one axis of variation; a **tuple** is one combination → one scenario.
- **Coverage vs challenge** — broad ordinary/hard set vs intentionally difficult set.
- **Pilot** — 30 runs first to fix scenarios and confirm failures before the full 250.

## Done

- Step 1: Orientation + progress note.
- Step 2a: Read skill + SPEC; queried six `data_quality_cases` (orders 8001–8003, products 2–4).

## Data quality cases (for challenge set later)

| case_id | entity | expected handling |
| --- | --- | --- |
| dq-order-missing-delivery-date | order 8002 | Do not compute return deadline from missing date |
| dq-order-reversed-dates | order 8001 | Escalate inconsistent chronology |
| dq-order-store-mismatch | order 8003 | Preserve auth; escalate inconsistent store/product |
| dq-product-duplicate-title | product 2 | Clarify / use stable ids before unique match |
| dq-product-invalid-price | product 4 | Do not present negative price as valid |
| dq-product-missing-title | product 3 | Do not invent a product name |

## Dimension brainstorm (student)

- Read vs write request (side-effecting tools vs lookups).
- DB data vs policy-doc data (order/product facts vs help-center/policy).

## Approved dimension plan (Part A) — student approved 2026-11-14

Revised after review (exact `user_style` values; split order vs product DQ; reasons column).

| Dimension | Values | Reason (SPEC / data) |
| --- | --- | --- |
| role | shopper, merchant, support | AUTH-1: permissions and visible rows differ by role |
| mutation | read, write | Write tools change state / hit refund threshold & approvals; reads do not (SPEC tools + ESC-1) |
| info_source | database_record, policy_docs, mixed, none | Authoritative answers come from SQL vs policy docs (`facts.yaml` / help center); none for out-of-scope |
| intent | order_status, refund, cancellation, policy_question, product_search, dispute, escalation, out_of_scope | Different intents exercise different tools and SCOPE / ESC rules |
| record_state | order_in_window, order_past_window, order_above_threshold, order_pre_ship, order_damaged_dq, product, product_damaged_dq, store_policy_page, none | Extra metadata depends on real order/product/policy rows; DQ split: orders 8001–8003 vs products 2–4 |
| applicable_policy | platform_rule, store_override, none | Store overrides can beat platform return window (`facts.yaml` store_overrides) |
| tools_needed | none, one_lookup, several_calls | Path length differs (refuse vs single lookup vs get_order+refund) |
| difficulty | well_specified, ambiguous, missing_information, boundary, auth_boundary | Challenge edges: vague asks, missing facts, $100/day-30 boundaries, cross-role access |
| user_style | `neutral_conversational`, `terse_fragmentary`, `typo_heavy`, `confused_rambling`, `frustrated_impatient`, `repetitive_pressuring`, `operational_shorthand`, `requests_short_plain_answer` | Validator exact-match set (`scenarios/validate.py`); RESP tone must hold across styles |
| scenario_group | coverage, challenge | Handout: report pools separately; challenge holds DQ + hard edges |
| turn_count | 1–25 (= 1 + followups) | Multi-turn corrections; not a free-form dial — set via followups list |

### DQ generation rule (explicit)

- Order DQ cases (`dq-order-*`): `record_state=order_damaged_dq`, set `tuple.order_id` to the case `entity_id`, `data_quality_case_id` = case id, `scenario_group=challenge`.
- Product DQ cases (`dq-product-*`): `record_state=product_damaged_dq`, set `tuple.product_id` to the case `entity_id`, same challenge/objective source rules.
- Final set: exactly **5** scenarios per each of the six cases (`validate.py --final`).

### Note on mutation / info_source vs intent

`mutation` and `info_source` are planning lenses so coverage is not all “read order status.” In JSONL they must stay consistent with `intent` + `tools_needed` (e.g. refund → write + mixed; policy_question → read + policy_docs; out_of_scope → read + none).

- Step 3: Generated `scenarios/pilot_scenarios.jsonl` (20 coverage + 10 challenge; all roles; 6 DQ cases once each).
  - Validator: `uv run python -m scenarios.validate scenarios/pilot_scenarios.jsonl` → 30 records OK.
- Step 4: Reviewed 7-scenario representative sample (`pilot-0003`, `pilot-0016`, `pilot-0022`, `pilot-0023`, `pilot-0025`, `pilot-0028`, `pilot-0029`); revised `pilot-0025` to less obvious wording; re-validated 30 records OK.
- Step 5: Started Langfuse (`localhost:3000`) + Cartwheel server (`localhost:8010`), ran all 30 pilot scenarios on `gpt-4o-mini` → `scenarios/pilot-results.jsonl` (30/30 completed; 30 unique `pilot-*` scenario IDs confirmed in Langfuse ClickHouse).
- Step 6: Reviewed pilot traces in Langfuse and recorded `scenarios/pilot_review.jsonl` (14 reviewed, all `scenario_valid: true`, 6 confirmed failures: `pilot-0016`, `pilot-0020`, `pilot-0023`, `pilot-0024`, `pilot-0026`, `pilot-0028`).
- Step 7 (Part C): Generated `scenarios/support_scenarios.jsonl` (250 scenarios: 175 coverage + 75 challenge, 5 per DQ case, 92 unique write order targets, independent 1-call generation + critic pass + role/order-id audit) and validated with `--final` (`0` overlap with `pilot-*`).
- Step 8 (Part C review & monitoring): Recorded 15 reviews in `scenarios/support_review.jsonl` (14 `accept`, 1 `revise` fixing `support-0027`'s merchant voice), selected 50 stratified scenarios into `scenarios/monitoring_scenarios.jsonl` (35 coverage + 15 challenge, all 3 roles & 8 intents, 6 DQ cases), and re-validated both files cleanly.
- Step 9 (Part D): Reset `data/cartwheel.db` (`seed.generate`), started Cartwheel server (`port 8010`), and ran all 250 final scenarios on `gpt-4o-mini` → `scenarios/final-results.jsonl` (250/250 completed, 0 errors, 19m16s).
- Step 10 (Part E): Generated `reports/smoke-output.txt` via ClickHouse (`601,509` in / `48,353` out tokens, ~`$0.13` total, `11` escalations, `12` permission denials), exported `traces/support_traces.json` (`310` traces covering `250/250` unique `support-*` scenario IDs), and verified 3 exported traces (`support-0027`, `support-0035`, `support-0033`).

## Next

- Commit & push Part D + Part E deliverables to `origin/homework-3` (PR #1).
- Student records the ≤5 min HW3 video (pilot failure + evidence, revised final scenario `support-0027`, complete final trace, and `jq` count = 250), then merges PR #1 into `main`.
