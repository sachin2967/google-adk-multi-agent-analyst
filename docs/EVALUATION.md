# Evaluation and limits

## What is measured today

1. **Unit and integration tests.** ADK graph construction, API validation,
   metric semantics, parameter rejection, read-only SQLite, service limits, and a real
   MCP stdio round trip. The end-to-end ADK-to-MCP-to-SQLite test uses a **scripted
   model**, so it validates orchestration and tool transport, not LLM quality.
2. **Tool regression (4 of 4).** `python scripts/run_benchmark.py` compares MCP
   aggregates with independent SQL on the synthetic fixture and writes
   `tool_regression_report.json` (git-ignored):
   - delivered revenue by category sums to the independent total
   - order counts by status match
   - overall average review matches
   - order counts by state match

## Live LLM evaluation (v2)

See [LIVE_EVALUATION.md](LIVE_EVALUATION.md) for the full protocol, results and error
analysis. On 33 frozen questions with 2 complete repeats at temperature 0, Gemini 3.5
Flash-Lite passed 57/66 trials as a single agent and 50/66 as the planner, executor and
verifier workflow. Numeric accuracy was 90% vs 85%, and both refused 14/14 unanswerable
requests. Median latency was 3.99 s vs 6.33 s and list-price cost $0.64 vs $1.41 per
1,000 questions. Actual spend was $0 on the free tier. The gap is directional
(sign test p = 0.07). Repeat 3 is partial because of the free-tier daily quota.

### Earlier v1 pilot (superseded)

A single-trial pilot on the 10 held-out v1 questions, run earlier on December 1, 2026,
reported single agent 8/10 and multi-agent 7/10. Its raw report
(`evaluation/analyst_live.json`) was git-ignored and is not in the repository, so those
numbers cannot be reproduced from committed artifacts. The v2 evaluation above replaces
them. The v1 set and `scripts/evaluate_live.py` remain for the offline CI preflight.

Concurrent load and real-data performance remain unmeasured.

## Run the v1 live script

For a Gemini Developer API run, set `ANALYST_MODEL` to an available Gemini model
ID, `GEMINI_API_KEY` to the API key and `GOOGLE_GENAI_USE_VERTEXAI=FALSE` in the
git-ignored `.env`. The evaluation script loads this file and honors environment
overrides. Check the project's billing tier before making provider calls.

```bash
python scripts/evaluate_live.py --live --split development --max-cases 2 --output evaluation/analyst_dev.json
python scripts/evaluate_live.py --live --split test --max-cases 10 --min-trial-interval 20
```

The default live report is `evaluation/analyst_live.json`. Use a distinct
`--output` path to retain both splits. The offline preflight report stays at
`evaluation/analyst_preflight.json`.

The scorer applies the tool's default delivered-status filter to revenue
queries unless the question groups by status or supplies a different filter.
Trial pacing controls the minimum time between trial starts. Reported latency
starts after the pacing delay and includes provider calls and MCP setup.
Provider errors are recorded separately from answer-scoring failures.
