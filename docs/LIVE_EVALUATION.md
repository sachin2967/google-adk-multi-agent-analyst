# Live LLM evaluation (v2)

First repeated, pre-registered live evaluation of the analyst. It compares a
deterministic tool baseline, a single tool-using agent and the planner → executor →
verifier workflow on the same frozen questions, using the same model and MCP tools.

**Headline (Gemini 3.5 Flash-Lite, temperature 0, 33 questions × 2 complete repeats).**
The single agent passed 57 of 66 trials (86%, 95% CI 77–95). The multi-agent workflow
passed 50 of 65 (77%, 65–89), plus one HTTP 503 that is reported separately. The
multi-agent workflow was not more accurate on any metric. It used **1.89× the tokens**
(95% CI 1.67–2.14) and **1.57× the mean latency** (1.33–1.83). The overall-pass
difference is −9 points (−19 to −0.5), and the single agent did better on 7 questions
against 1 (sign test p = 0.07). Treat the accuracy gap as directional and the cost gap
as established. Intervals resample questions, not trials (see
[Uncertainty](#uncertainty)).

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
| Scorer and runner | Commit `7dae7ca` (17:04:08Z), before the first trial (started about 17:04:58Z, finished 17:05:05Z). `src/evaluation/live.py` and `live_report.py` are byte-identical between `7dae7ca` and the results commit `07d09b1`. |
| Post-hoc rules (disclosed) | Added in `07d09b1` after the batch stopped and before results were reported: the headline uses complete repeats only, plus the paired sign test. Added in the December 2 review: provider errors are left out of model-quality rates, unsupported claims are split into their two causes, and question-level intervals are reported. None of these changes any per-trial score. |
| Ground truth | Hand-written SQL against the raw tables, separate from the tool's query builder. It matches the tool on 20/20 answerable questions. |
| Reuse | 12 questions come from the v1 set, whose test split had one earlier live trial. No prompt was tuned on it. |

A test (`test_frozen_question_set_is_unchanged_and_large_enough`) fails if the file's
hash changes.

**Integrity audit (December 2).** The LF SHA-256 of the question file is `28a13ab9…41cf`
at `545484e`, `7dae7ca`, `07d09b1` and the current head, so the file never changed. The
commit order above rests on local commit timestamps. GitHub has no record of a push
before 17:58Z, when all three commits were pushed together, so there is no server-side
proof that the commits came first. The database used for SQL truth has the SHA-256
recorded in the report (`eb9e64ef…`).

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
- **Unsupported claim:** the OR of two failures, which are now also reported separately:
  - **ungrounded answer**: a reported number that no tool response in the run contains;
  - **answered instead of declining**: any answer to an unanswerable or ambiguous question.
- **Tool-call validity:** an allowlisted tool with arguments inside the tool's accepted
  domain (metric, grouping, status, two-letter uppercase state, limit 1–100).
- **Provider errors** (rate limits, 5xx, timeouts) say nothing about model behaviour.
  They are reported as `provider_errors` and `provider_error_rate`, and are left out of
  every model-quality rate, the paired comparison, latency and tokens. The original
  report counted them as failures, which lowered the multi-agent pass rate to 50/66 and
  its clarification rate to 6/12.

**Checker validation.** I compared the checker with a manual reading of 12 randomly
sampled passing trials (seed 20261201) and all 25 failing trials in the complete repeats.
All 37 labels agreed. A second, independent review on December 2 re-read all 25 failing
trials and 15 other passing trials (seed 42) against the SQL ground truth, and also
agreed with every label. The 20 SQL answers match the tool's output exactly, including
float values. No LLM judge was used, so there is no judge to validate.

**Offline reproduction.** `python scripts/run_live_evaluation.py verify` re-scores all
151 recorded trials from their raw answer text and tool calls, then rebuilds the report
and diffs it against the committed JSON. It reproduced every recorded per-trial score
(0 mismatches over 14 fields × 151 trials) and the original report exactly. The trials
predate saving tool responses, so grounding is re-checked by replaying each recorded
tool call against the seeded database. Those replayed counts also match the recorded
ones. CI runs `verify` on every push.

## Results

Complete repeats 1–2: 66 trials per LLM system (40 answerable, 14 refuse, 12 clarify).
The multi-agent workflow had one HTTP 503 (on a clarify question), so 65 of its trials
were scored. Square brackets give the 95% question-level interval.

| Metric | Oracle tool baseline | Single agent | Planner / executor / verifier |
| --- | ---: | ---: | ---: |
| Answer accuracy vs SQL (answerable) | 20/20 (100%) | **36/40 (90%)** [78, 100] | 34/40 (85%) [73, 95] |
| Strict answer pass | 20/20 | **36/40 (90%)** [78, 100] | 30/40 (75%) [58, 90] |
| Correct refusals (unanswerable) | n/a | 14/14 (100%) [59, 100]¹ | 14/14 (100%) [59, 100]¹ |
| Asked to clarify (ambiguous) | n/a | **7/12 (58%)** [25, 92] | 6/11 (55%) [17, 91] |
| Answered instead of declining | n/a | 5/26 (19%) [4, 35] | 5/25 (20%) [4, 38] |
| Ungrounded answers | 0 | 0/66 [0, 11]¹ | 0/65 [0, 11]¹ |
| Tool-call validity | 20/20 | 45/49 (92%) [81, 100] | 41/45 (91%) [80, 100] |
| Overall pass | n/a (needs oracle args) | **57/66 (86%)** [77, 95] | 50/65 (77%) [65, 89] |
| Provider errors (separate) | 0 | 0/66 | 1/66 (HTTP 503) |
| Latency p50 / p95 | < 0.01 s | **3.99 s / 6.84 s** | 6.33 s / 8.68 s |
| Mean latency | — | **4.47 s** [3.89, 5.11] | 7.01 s [6.25, 7.85] |
| Mean tokens per trial | 0 | **1,291** [1,130, 1,470] | 2,442 [2,099, 2,819] |
| Model requests per trial | 0 | 1.74 | 3.69 |
| List-price cost per 1,000 questions | $0 | **$0.64** | $1.43 |
| Same pass/fail on both repeats | — | 30/33 (91%) | 28/32 (88%)² |
| Passed every repeat | — | 27/33 | 23/32² |

¹ All or none of the questions passed, so the bootstrap interval collapses to a point.
The bracket is an exact Clopper–Pearson interval over questions (7 refuse questions, or
33 questions for ungrounded answers).
² One question has a single scored multi-agent trial because of the 503.

![Live evaluation results](images/live-evaluation-results.png)

**Cost.** The project is on the Gemini free tier: the quota that stopped the run is the
free-tier daily quota. Actual spend was **$0.00**. List prices are Gemini 3.5 Flash-Lite
Standard paid tier: $0.30 per 1M input tokens and $2.50 per 1M output tokens, with
thinking tokens counted as output (none were reported). All 151 trials used 250,391
prompt and 32,686 output tokens, worth $0.16 at those prices.

## Uncertainty

The 2 repeats of a question share the prompt and run at temperature 0, so they are not
independent samples. Treating the 66 trials as independent would overstate precision.
The intervals therefore come from a percentile bootstrap that resamples **questions**
(10,000 replicates, seed 20261202), keeps all repeats of a question together, and is
stratified so every replicate keeps 20 answerable, 7 refuse and 6 clarify questions.
Paired differences resample the same questions for both systems.
Code: [`src/evaluation/live_stats.py`](../src/evaluation/live_stats.py).

**Paired comparison against the single agent** (difference in percentage points, or
ratio for cost):

| Metric | Multi-agent − single | Oracle tool baseline − single |
| --- | ---: | ---: |
| Answer accuracy (answerable) | −5 [−20, +10] | +10 [0, +22.5] |
| Strict answer pass | −15 [−25, −5] | +10 [0, +22.5] |
| Clarification (ambiguous) | −4 [−50, +30] | n/a |
| Refusal (unanswerable) | 0 | n/a |
| Answered instead of declining | +1 [−15, +21] | n/a |
| Tool-call validity | −1 [−6, +5] | n/a |
| Overall pass | −9 [−19, −0.5] | n/a |
| Mean latency | +2.5 s [+1.6, +3.4]; ×1.57 [1.33, 1.83] | n/a |
| Mean tokens | +1,151 [+866, +1,447]; ×1.89 [1.67, 2.14] | n/a |

Sign test over questions whose pass rates differ: single better on 7, multi better on 1,
two-sided p = 0.07.

**Per category** (pass rate, 95% question-level interval):

| Category | Questions | Single agent | Multi-agent | Multi − single |
| --- | ---: | ---: | ---: | ---: |
| Answerable (strict) | 20 | 90% [78, 100] | 75% [58, 90] | −15 [−25, −5] |
| Answerable (value only) | 20 | 90% [78, 100] | 85% [73, 95] | −5 [−20, +10] |
| Refuse | 7 | 100% [59, 100]¹ | 100% [59, 100]¹ | 0 |
| Clarify | 6 | 58% [25, 92] | 55% [17, 91] | −4 [−50, +30] |

Reading: the strict-answer gap comes from the multi-agent workflow's rejected first tool
calls and its misreadings (see below). On value alone, the two systems cannot be told
apart at n = 20. The clarify and refuse categories are too small for anything but large
effects. The token and latency costs are the only differences whose intervals sit far
from zero.

**Latency** is wall time for one run on a Windows 11 laptop over a home connection. It
includes MCP subprocess start-up, model calls and tool calls, and excludes pacing.

**Variance.** Temperature 0 did not make outputs identical: the answer text matched
across repeats on only 36–41% of questions. The differences were mostly JSON whitespace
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
   checker cannot catch, because no number was reported (they are over-refusals, not ungrounded answers).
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
python scripts/run_live_evaluation.py report
# Offline and read-only: re-score the trials and diff against the committed report.
python scripts/run_live_evaluation.py verify
```

The runner exits with code 3 at the daily quota and code 4 if a 429 names a quota that
is not free-tier, so a billed run stops for the operator to decide. New trials also
store the raw tool responses, so grounding can be re-checked without replaying tools.
CI runs the scorer, `verify`,
aggregation and an end-to-end trial with a scripted model, with no API key.
