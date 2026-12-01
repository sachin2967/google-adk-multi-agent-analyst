# Live LLM evaluation (v2)

First repeated, pre-registered live evaluation of the analyst. It compares a
deterministic tool baseline, a single tool-using agent and the planner → executor →
verifier workflow on the same frozen questions, using the same model and MCP tools.

**Headline (Gemini 3.5 Flash-Lite, temperature 0, 33 questions × 2 complete repeats).**
The single agent passed 57 of 66 trials (86%); the multi-agent workflow passed 50 of 66
(76%). Multi-agent used 1.9× the tokens and 1.6× the median latency and was not more
accurate. The single agent did better on 7 questions and the multi-agent workflow on 1.
A two-sided sign test gives p = 0.07, so the direction is consistent but not
statistically established at this sample size.

> **Status.** The batch stopped at the Gemini free-tier daily request quota after 151 of
> 198 planned trials. Repeats 1 and 2 are complete for both systems; repeat 3 covers 9–10
> questions per system. Headline numbers use complete repeats only. The 19 repeat-3
> trials that did run (single 9/9, multi 8/10 passed) are listed separately in the report.
> [Resume](#reproduce) after the quota resets to complete repeat 3. The report then
> includes it automatically.

Artifacts: [report](../evaluation/live_evaluation_report.json) ·
[raw trials](../evaluation/live_trials_v2.jsonl) ·
[run metadata](../evaluation/live_run_meta.json) ·
[frozen questions](../data/analyst_questions_v2.json) ·
[scorer](../src/evaluation/live.py) · [aggregation](../src/evaluation/live_report.py) ·
[runner](../scripts/run_live_evaluation.py)

## Pre-registration

| Item | Value |
| --- | --- |
| Question set | `data/analyst_questions_v2.json`, 33 questions: 20 answerable, 7 unanswerable (refuse), 6 ambiguous (clarify) |
| SHA-256 (LF line endings) | `28a13ab9d53266016cea17d657c13cce5ce779bb40a340e9b11a0a09fb2941cf` |
| Frozen in commit | `545484e`, committed before any v2 live call |
| Scorer and runner | Commit `7dae7ca`, also before any v2 live call. Later commits added only the complete-repeat rule, the paired comparison and the chart. Per-trial scores are unchanged. |
| Ground truth | Hand-written SQL against the raw tables, separate from the tool's query builder. It matches the tool on 20/20 answerable questions. |
| Reuse | 12 questions come from the v1 set, whose test split had one earlier live trial. No prompt was tuned on it. |

A test (`test_frozen_question_set_is_unchanged_and_large_enough`) fails if the file's
hash changes.

## Systems

| System | Description |
| --- | --- |
| Oracle tool baseline | Calls `analyze_commerce` with the oracle arguments from the frozen set. It has no language understanding, so it only bounds the tool layer on answerable questions. |
| Single agent | One ADK `LlmAgent` with the same MCP toolset and the answer-format instruction. |
| Multi-agent | The production `SequentialAgent`: schema-constrained planner → MCP executor → verifier. The answer-format instruction is appended to the verifier only. |

Both LLM systems used `gemini-3.5-flash-lite` at temperature 0. Each question ran 3 times
per system (2 complete so far), with the order of the two systems alternated. The
existing limits stayed in force: 8 LLM calls, 128 events and a 60 s deadline per run.
Trials ran one at a time, paced to about 9 requests per minute. A per-minute 429 would
get one retry after 65 s, but none occurred. The daily-quota 429 stopped the batch.

## Scoring (deterministic, no LLM judge)

- **Numeric accuracy:** an answerable trial is correct when the reported metric, grouping
  and every record match the SQL result. **Tolerance:** integer truth (counts) must match
  exactly. Other values must be within 0.01 absolute or 1e-6 relative, so averages to two
  decimals and revenue to whole rupees pass, and revenue rounded to thousands fails.
- **Strict pass (answerable):** numeric accuracy, plus every metric-tool call uses the
  oracle's arguments. Revenue's implicit delivered filter is normalised.
- **Correct refusal:** `supported=false` with a reason and no metric-tool call. Asking for
  clarification also counts as declining safely.
- **Correct clarification:** `supported=false`, `clarification_needed=true`, a reason and
  no metric-tool call.
- **Unsupported claim:** an answer to an unanswerable or ambiguous question, or any
  reported number that no tool response in that run contains.
- **Tool-call validity:** an allowlisted tool with arguments inside the tool's accepted
  domain (metric, grouping, status, two-letter uppercase state, limit 1–100).
- Provider errors count as failures in every rate and are excluded from latency and tokens.

**Checker validation.** I compared the checker with a manual reading of 12 randomly
sampled passing trials (seed 20261201) and all 25 failing trials in the complete repeats.
All 37 labels agreed. No LLM judge was used, so there is no judge to validate.

## Results

Complete repeats 1–2: 66 trials per LLM system (40 answerable, 14 refuse, 12 clarify).

| Metric | Oracle tool baseline | Single agent | Planner / executor / verifier |
| --- | ---: | ---: | ---: |
| Overall pass | n/a (needs oracle args) | **57/66 (86.4%)** | 50/66 (75.8%) |
| Numeric accuracy (answerable) | 20/20 (100%) | **36/40 (90.0%)** | 34/40 (85.0%) |
| Strict answer pass | 20/20 | **36/40 (90.0%)** | 30/40 (75.0%) |
| Correct refusals (unanswerable) | n/a | 14/14 (100%) | 14/14 (100%) |
| Asked to clarify (ambiguous) | n/a | **7/12 (58.3%)** | 6/12 (50.0%) |
| Unsupported claims | 0 | 5/66 (7.6%) | 5/66 (7.6%) |
| Tool-call validity | 20/20 | 45/49 (91.8%) | 41/45 (91.1%) |
| Provider errors | 0 | 0 | 1 (HTTP 503) |
| Latency p50 / p95 | < 0.01 s | **3.99 s / 6.84 s** | 6.33 s / 8.68 s |
| Mean tokens per trial | 0 | **1,291** | 2,442 |
| Model requests per trial | 0 | 1.74 | 3.69 |
| List-price cost per 1,000 questions | $0 | **$0.64** | $1.41 |
| Same pass/fail on both repeats | — | 30/33 (91%) | 29/33 (88%) |
| Passed every repeat | — | 27/33 | 23/33 |

![Live evaluation results](images/live-evaluation-results.png)

**Cost.** The project is on the Gemini free tier: the quota that stopped the run is the
free-tier daily quota. Actual spend was **$0.00**. List prices are Gemini 3.5 Flash-Lite
Standard paid tier: $0.30 per 1M input tokens and $2.50 per 1M output tokens, with
thinking tokens counted as output (none were reported). All 151 trials used 250,391
prompt and 32,686 output tokens, worth $0.16 at those prices.

**Latency** is wall time for one run on a Windows 11 laptop over a home connection. It
includes MCP subprocess start-up, model calls and tool calls, and excludes pacing.

**Variance.** Temperature 0 did not make outputs identical: the answer text matched
across repeats on only 36–39% of questions. The differences were mostly JSON whitespace
and float formatting. The pass/fail outcome was stable on 88–91% of questions.

## Error analysis

Failures in complete repeats, grouped by root cause. Categories come from the checker
(`failure_category`); root causes come from reading the traces.

| Root cause | Single | Multi | Checker categories |
| --- | ---: | ---: | --- |
| State name not mapped to the two-letter code (Karnataka, Tamil Nadu, Maharashtra) | 4 | 6 | `over_refusal`, `correct_value_strict_args_mismatch` |
| Guessed a metric for an ambiguous question | 5 | 5 | `missed_clarification` |
| Misread an answerable question | 0 | 3 | `over_refusal`, `wrong_tool_arguments` |
| Malformed JSON output | 0 | 1 | `invalid_output` |
| Provider error (HTTP 503) | 0 | 1 | `provider_error` |
| **Total failed trials** | **9** | **16** | |

1. **State names.** The tool requires `state="TN"`. Asked about Tamil Nadu, the single
   agent called `analyze_commerce(state="Tamil Nadu")`, got a validation error and
   declined with *"State must be provided as a two-letter uppercase code."* It never
   retried with `TN`. Multi-agent retried with `KA`/`MH` after the failed call and got
   the right number, but the invalid first call fails the strict check (4 trials).
2. **Fabricated rationale.** For the same Tamil Nadu question, the multi-agent planner
   made no call and declined: *"The commerce dataset contains US states only."* The data
   is Indian states. On the second repeat it again declined without a call, claiming
   Tamil Nadu was outside the supported regions. Both are false claims the numeric
   checker does not count as unsupported claims, because no number was reported.
3. **Guessing instead of clarifying.** For *"Give me the total for MH."* both systems
   reported delivered revenue (1,844,479.22) without asking whether "total" meant revenue
   or orders. The number matches the tool output, so it is not a hallucination, but it is
   a guess. Both systems did this on "total for MH" and "compare performance across
   months". The multi-agent planner's output schema has no clarification field, so the
   workflow can only clarify if the verifier overrides an executed plan.
4. **Misreading.** Asked *"How many orders are there across all statuses?"*, multi-agent
   grouped by status and returned three rows instead of the total of 1,200. In another
   trial it declined *"revenue from orders that are shipped but not yet delivered"*,
   reasoning that a single status filter could not express it, when `order_status="shipped"`
   does. For *"Count all orders for customer state ZZ"* it answered 0 on one repeat and
   declined ZZ as invalid on the other. The frozen expectation is 0, but declining an
   unknown state code is a defensible reading.
5. **Malformed output.** One verifier answer contained a raw newline inside the
   `"supported"` key, which made the JSON invalid even though the value was correct.

**What the results do and do not support.** On this tool surface, the extra planner and
verifier steps added cost and latency without improving accuracy, refusals or grounding.
No trial in either system reported a number missing from its own tool output, and both
refused all 7 unanswerable or unsafe requests. The largest fixable error is input
normalisation for state names; ambiguity handling is next. Any fix must be evaluated on a
new frozen set, because v2 has now been seen.

## Limitations

- Synthetic data and a narrow, allowlisted tool surface. Results do not transfer to
  text-to-SQL or real business data.
- One model, one provider and one machine. Two complete repeats so far (repeat 3 partial),
  and 33 questions, so differences of a few trials are within noise.
- The "ambiguous" labels are the author's judgement. Some reviewers might accept a
  revenue answer to "How are sales doing?".
- The checker scores numbers and structure, not prose. Non-numeric false statements (for
  example "US states only") are found by reading traces, not by the metric.
- The question author also wrote the scorer. There was no independent human labelling.
- No concurrency or load testing. Free-tier latency may differ from paid-tier latency.

## Reproduce

Set `GEMINI_API_KEY` in the environment or in the git-ignored `.env`. The runner never
logs the key and does not write it to the trials file.

```bash
python data/create_db.py
# Live and resumable: skips trials already in evaluation/live_trials_v2.jsonl.
python scripts/run_live_evaluation.py run --model gemini-3.5-flash-lite --repeats 3
# Offline: rebuilds the report and chart from the recorded trials.
python scripts/run_live_evaluation.py report --meta evaluation/live_run_meta.json
```

The runner exits with code 3 at the daily quota and code 4 if a 429 names a quota that
is not free-tier, so a billed run stops for the operator to decide. CI runs the scorer,
aggregation and an end-to-end trial with a scripted model, with no API key.
