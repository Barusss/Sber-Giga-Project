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

- Task success = exact expected relation, scoped literal evidence and correct
  complete expected tool calls / all attempted tasks.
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
