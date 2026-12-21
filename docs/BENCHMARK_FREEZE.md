# Final benchmark handoff

The comparison pipeline uses model judgments backed by scoped, literal sources.
Deterministic provenance, physical numeric conflicts, unresolved source defects
and explicit incomplete approval remain barriers. Semantic signals are reported
as diagnostics when a grounded review resolves them. A completed judgment may
be reused only under the existing evidence and consistency checks.

Targeted tool selection groups up to six independent jobs when the combined
claim scope and request reservation fit. Native calls are routed to their
individual claim scopes. Finalization still receives the full evidence packet.
Selection-only requests omit the final quotation catalog and repeated source
fragments; no source is removed from the final judgment. The existing
Matching/Coverage/Source Recovery batching and checkpoints are retained.

## Evaluation

- Freeze the revision, model, thinking, tools, grouping, thresholds, corpus and
  independent reference labels before a paid run.
- Run the offline regression tests, including
  `tests/test_final_benchmark_simplification.py`.
- Use the same input documents and settings for before/after comparisons.
- Report technical completion separately from semantic task success. A paused
  operation is incomplete. Do not equate fulfilled requirements with accuracy.
- Report native tool call correctness against independently annotated necessary
  calls, including no-tool cases. Keep orchestrator calls and invalid calls
  separate. Report argument accuracy independently.
- Report latency p50/p95 for complete comparable tasks and HTTP requests
  separately. Report input/output/cached tokens, request count, cost when
  billing data exists and cost per successful task.
- Report precision/recall/F1 only where the reference is sufficiently complete.
  Record incorrect confirmations and unresolved judgments with their evidence.
- Set an explicit paid budget and stop before sending an over-budget request.
  Never modify labels or retry paid responses merely to improve metrics.

Offline measurements of request size are byte counts, not provider token usage
or evidence of semantic quality. A limited live pilot is necessary to validate
the grouped tool selection format and actual savings on unseen documents.

## AI-assisted review results

The six automated categories are analytical outcomes, not engineering approval.
A probable or partial match remains a review recommendation. Incomplete runs
retain available evidence and are not counted as successful executions. Explicit
conflicts must never be treated as positive confirmations. Human decisions
are stored separately and do not rewrite the automatic category.

From `backend/`, run the offline viewer on a saved result:
`PYTHONPATH=. python scripts/benchmark_assisted_review.py result.json`.
Optionally add `--reference reference.json`. The reference maps stable TU
requirement IDs to independently annotated expected `outcome` (one of
substantiated, probable, partial, contradiction, no_evidence, incomplete) and
`evidence_relevant` (boolean, reviewed against the actual citations for every
positive prediction). Freeze expected outcomes before running the model; judge
the actual citations independently afterwards. Missing reference cases or
unjudged positive evidence leave task success unavailable. Rates are fractions
0–1. Proposed evidence rate is descriptive, not a quality metric. Report the
original end-to-end/task and tool benchmarks, latency, and usage alongside it.
