# Targeted tool benchmark

40 synthetic engineering scenarios, 8 development / 32 evaluation. This measures a
single Targeted tool-selection round and final answer, using the production
`TargetedTools` dispatcher with a benchmark-specific prompt and synthetic candidate
pool. It does not measure document OCR, full matching, or engineering validation.
The two splits share templates; they are not independent real-document holdouts.
Cases were adapted for the actual dispatcher (including independent parallel
calls in the sequence category, not unsupported dependent tool chains).

From backend (or inside API container), after applying migrations:

```bash
alembic upgrade head
python -m app.benchmark_execution.targeted_cli --split all --out /tmp/targeted-reference.json --git-sha FULL_COMMIT_SHA --persist
# Explicitly billable; default evaluation split has 32 cases; one repeat.
python -m app.benchmark_execution.targeted_cli --live --split evaluation --out /tmp/targeted-live.json --git-sha FULL_COMMIT_SHA --persist
```

Replace FULL_COMMIT_SHA with the actual tested commit. Use a durable mounted path
instead of /tmp on ephemeral containers. Keep the adjacent checkpoint JSON;
rerunning the same command resumes completed cases and preserves the run ID.
An interrupted in-flight case blocks resumption rather than risking duplicate
billing. Use distinct output paths for different models/configurations.
At most two logical model requests per case (provider retries may differ).
No provider is called in reference mode. Do not report its scripted answers
or local latency as empirical model performance.

- Task success = exact expected relation and disclosed literal evidence / all
  attempted tasks; strict success additionally requires the expected tool calls.
- Tool calling = successful, expected name+argument calls / all requested calls.
  Zero calls produces null, not 100%. Expected-call recall and dispatcher
  validity are shown separately. Duplicates and extra calls are not correct.
- Latency is elapsed per task, including selection/finalization for live runs,
  local replay for reference; p50 and p95 use linear interpolation.
  Small sample warnings are retained.
- Optional token/cost metrics are not reported until reliable usage is wired.
- Saved reports record the dataset content SHA, model, thinking, max tokens,
  code SHA, split, repeats and case-level outcomes. Comparison requires identical
  dataset, split, mode, schema, repeat and task counts.
- Enable the existing admin feature/token to view /admin/benchmarks.
  No API endpoint can start a paid run or write a benchmark.

## Evaluation protocol v3

The original 40 cases, labels and split are frozen. No evaluation example
was removed or relabelled after inspecting model answers. This is a synthetic
benchmark, not an independent engineering gold corpus. In particular, sequence
cases require the final evidence rather than a preliminary record, and the
strict call list is a reference policy, not the only possibly useful tool plan.

The primary Task Success is now the same for tools and no-tools: correct
relation, ID and complete literal evidence actually disclosed to the model.
The strict score additionally requires exactly the expected successful calls;
it is N/A without tools. Tool selection, argument accuracy, execution and
expected-call recall are separate; an extra call is not a dispatcher error.
The new schema_version 3 deliberately prevents comparison with old schema 2
reports as if the metric were unchanged. To compare historical answers, replay
their original fixture and successful tool reports through score_answer;
do not re-query the provider for historical results.

Run the live baseline with the same initial input, no tools:
```bash
python -m app.benchmark_execution.targeted_cli --live --without-tools --split evaluation --out /tmp/targeted-without-v3.json --git-sha FULL_COMMIT_SHA --persist
```
This measures access to extra evidence, not an equal-full-information ablation.
Use distinct checkpoint paths. No new paid experiments were performed to set
the scoring criteria.

## Selection and bounded local orchestration

The native-selection system prompt contains no answer schema. A model may
request up to 12 scoped calls or return `{"no_tools":true}`. Its textual
answer is never accepted as a final judgment (an unexpected JSON object is
logged; malformed JSON/call envelopes are rejected). Final JSON is a separate
request even if no native tool was requested. Thus live tool mode uses at most
two logical model requests per case; a tool-free baseline still uses one.

The shared production/benchmark router may fill unresolved retrieval and numeric
gaps using only visible candidates, claim text, scope and remaining rank
availability. Total dispatched native and local calls are capped at 12. It never uses
evaluation labels or reads undisclosed sources to choose a call. Its decisions
are retrieval hints, not proof of compliance. Final evidence remains scoped.
Production keeps existing context/byte limits and direct-JSON path when all
candidates are visible with no detected gap.

The metric schema and evaluation labels are unchanged. `execution_protocol`
prevents mixing checkpoints across orchestration versions. Native Tool Calling,
argument accuracy, strict success and expected-call recall still score only
model calls. Automatic calls are **not** counted as model successes:
`orchestrator_calls`, `orchestrator_matching_calls`,
`orchestrator_correct_percent` and `assisted_expected_call_recall_percent`
describe the assisted system separately. Case reports contain call origin and
local routing reason; selection outcomes show native calls, no-tools and
unexpected content. Reference mode remains scripted, not empirical.

### Independent numeric verification and redundant calls

Retrieval and numerical verification are separate gaps. The router uses only
visible material and actual scoped tool results, with at most two local passes
(the second is numeric-only). Local numeric verification can access a candidate
already disclosed by search for that same condition; native calls are still
restricted to initial pairs. Unknown comparisons are not contradictions.
The total dispatched calls remain capped at 12 and the model has at most two
logical requests per task.

The selector is instructed not to reread sufficient literal sources or
administrative notes. The dispatcher skips native reads only when the visible
source is an exact copy of the requirement or a standalone administrative note
and the context is known to be available. Preview reads remain allowed. Skipped
calls are counted as native requests, not executions or correct calls, and
recorded in `native_skipped_calls` and `native_skipped_reasons`. They do not
consume local recovery dispatch slots. Scripted reference mode still checks
the unchanged reference tool policy without this filter. No gold labels guide
routing and no automatic calls count as successful native selections.

## Expanded synthetic corpus (targeted-v3, metric schema 4)

The original 40 cases remain the default and are unchanged. The expanded
JSON corpus contains 200 independently authored/reworked synthetic tasks in
50 families (42 derived from the supplied expansion, 8 numeric families).
Family-disjoint development/evaluation splits contain 40/160 tasks. Of
these 24/92 require tools and 16/68 require no calls. All three native tools,
multi-tool cases and alternate evidence paths are covered. No PDF/DOCX is
generated or required for this isolated dispatcher benchmark.

Each case specifies literal sources, initial visibility, valid alternative
answers and complete acceptable call plans, and the rationale. Alternative
plans have equal budgets; scoring chooses one best-matching plan after
execution. Duplicate/unnecessary calls never earn extra credit, and
orchestrator calls never count as native model calls. The answer must match
a gold relation and evidence ID, contain the required literal span in a
disclosed source, and disclose the required source even for a null answer.
The corpus is structurally validated through the actual dispatcher before
a run. The synthetic labels are not independently engineer-certified.

From backend/ (no paid requests):
```bash
python -m app.benchmark_execution.targeted_cli --dataset app/benchmarks/data/targeted_v3.json --split all --out /tmp/targeted-expanded-reference.json --git-sha FULL_COMMIT_SHA
```

For a paid evaluation add `--live` and use `--split evaluation`; use a
separate output/checkpoint for `--without-tools` and optionally `--persist`.
Start with the development split. The full evaluation with tools runs up
to 320 logical model requests (plus possible HTTP retries); the no-tools
baseline uses 160. Do not mix the old/new metric schemas or local/live
latencies. Report p50/p95, Task Success, native Tool Calling, strict success,
and separate assisted metrics. The scripted reference only establishes
fixture/scorer consistency, never model accuracy. `numeric_verifier_diagnostics`
reports disagreement between the actual verifier and expected numerical
relation; such disagreement is not a successful numerical check even if the
call syntax and scope were correct. Production verification is unchanged.

### Scoped physical-unit verification

The numerical verifier now compares compatible dimensions (voltage, active
and apparent power separately, pressure, length, time, frequency, mass flow,
Celsius/Fahrenheit) using exact rational conversion of parsed values. Scope
and explicit equipment identifiers must agree before cross-unit comparisons
are credited. Explicitly restricted operating ranges that cannot cover a
required range are mismatches; a different range without clear semantics
remains unknown. Scalar bounds and supported intervals use converted units.
Mixed-unit interval endpoints, ambiguous table structures, and conditions
that cannot be resolved remain conservative. Numeric agreement alone is not
proof that the engineering obligation is satisfied.

The expanded reference run must produce 24/24 numerical verification
agreements (8 matches, 8 mismatches, 8 unknowns). The JSON gold corpus is
unchanged. This is a deterministic regression target, not a live model
accuracy estimate or independent validation of engineering documents.
