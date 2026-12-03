# Commerce Analyst: Google ADK + MCP

[![CI](https://github.com/sachin2967/google-adk-multi-agent-analyst/actions/workflows/ci.yml/badge.svg)](https://github.com/sachin2967/google-adk-multi-agent-analyst/actions/workflows/ci.yml)
![Python 3.11](https://img.shields.io/badge/python-3.11-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

A local-first, tool-using analytics agent. A Google ADK `SequentialAgent` runs a
planner, an MCP-backed executor and a verifier. The executor talks over MCP stdio to a
separate Python process that exposes only parameterized, read-only aggregate tools over
a seeded SQLite fixture. The model never supplies SQL or Python.

**At a glance**

| | |
| --- | --- |
| **Problem** | Answer business questions over a commerce database with LLM agents that cannot run arbitrary SQL, and measure whether a multi-agent design actually helps |
| **Result** | In a pre-registered evaluation on Gemini (33 questions, two full repeats), a **single agent passed 57/66** trials and the planner–executor–verifier workflow passed **50/65** scored trials while using **1.89× the tokens**: the extra agents did not pay off here |
| **Engineering** | Google ADK `SequentialAgent`, read-only parameterized MCP tools over stdio, frozen question sets, scripted-model CI, separate scoring of answers, tool intent, refusals, provider errors, latency and tokens |
| **Stack** | Python · Google ADK · Gemini · MCP (FastMCP) · SQLite · FastAPI · Streamlit |

> **Scope.** This prototype uses a **synthetic** database. CI exercises the workflow
> with a scripted model. A separate, pre-registered live evaluation compares a tool
> baseline, a single agent and the multi-agent workflow on Gemini 3.5 Flash-Lite
> ([results](#live-evaluation-results)).
>
> **Try it locally:** follow the [Quickstart](#quickstart) and inspect the
> [dashboard preview](docs/images/synthetic-commerce-metrics.png). The demo runs locally.

![Streamlit commerce metrics grouped by category on the seeded database](docs/images/synthetic-commerce-metrics.png)

*The metrics tab queries the seeded synthetic database. The model is unconfigured in this capture.*

## Highlights

- **Real ADK and MCP:** three `LlmAgent` steps (`analytics_planner`,
  `mcp_analytics_executor`, `analytics_verifier`) and a real stdio MCP server/client
  with tool discovery and calls, tested with the official MCP Python SDK.
- **Constrained data access:** two tools, schema metadata and a fixed set of metrics
  (`revenue`, `orders`, `average_review`, `average_delivery_days`) grouped by `none`,
  `category`, `state`, `month` or `status`. Inputs are validated against allowlists;
  query structure is application-authored and filter values are bound parameters.
- **No code execution:** caller-supplied SQL or Python is never accepted or run.
- **Bounded serving:** operator API key in production, 64 KiB request bodies, two
  concurrent analyses per process, eight LLM calls per run, 128 events, capped answer
  size and a 60 s deadline (overload returns 429, timeout 504).
- **No silent fallback:** `POST /api/analyze` returns 503 until a model is configured.
- **Local or hosted models:** Ollama through LiteLLM, or any ADK-supported model.

## Evaluation

| Check | Result | What it shows |
| --- | --- | --- |
| Test suite | Ruff lint and format plus pytest | ADK graph, API validation, metric semantics, parameter rejection, read-only SQLite, MCP stdio round trip, service limits |
| Tool regression (`scripts/run_benchmark.py`) | 4 of 4 pass | MCP aggregates match independently written SQL on the synthetic fixture |
| Live LLM evaluation (33 frozen questions, 2 complete repeats) | Single agent 57/66 pass, multi-agent 50/65 (+1 provider error); multi-agent used 1.9× the tokens | Answer accuracy against SQL, refusals, clarification, grounding, tool-call validity, latency, tokens and cost, with question-level 95% CIs; reproduced offline in CI ([details](docs/LIVE_EVALUATION.md)) |

The 4 cases are delivered revenue by category, order counts by status, overall average
review and order counts by state. They validate the data tools, not natural-language
understanding, and say nothing about production scale. See
[docs/EVALUATION.md](docs/EVALUATION.md).

### Frozen questions and offline preflight

The [frozen set](data/analyst_questions_v1.json) contains 12 authored
questions about the seeded synthetic database. Supported cases use separately
authored SQL to compute the expected result. The deterministic contract receives
oracle tool arguments and matched SQL on **8 of 8** supported cases.
The four unsupported questions form the refusal portion of the held-out split.
The offline preflight measures the tool contract.

```bash
python data/create_db.py
python scripts/evaluate_live.py --split all --max-cases 12
```

See the [offline preflight report](evaluation/analyst_preflight.json).

## Live evaluation results

Gemini 3.5 Flash-Lite at temperature 0 answered 33 frozen questions: 20 answerable with
hand-written SQL ground truth, 7 that should be refused and 6 ambiguous ones that need a
clarifying question. Each question ran on each system in every repeat. Scoring is
deterministic, with no LLM judge. The question set (SHA-256 `28a13ab9…41cf`) and the
scorer were committed before the first live call.

**The single agent wins.** The planner → executor → verifier workflow was not more
accurate on any metric. It used **1.89× the tokens** (95% CI 1.67–2.14) and **1.57× the
mean latency** (1.33–1.83).

Intervals are 95% bootstrap intervals that resample *questions*, not trials, because
the repeats of one question are not independent. Provider errors are reported on their
own and are not counted as model failures.

| Metric (complete repeats 1–2) | Tool-only baseline (oracle args) | Single agent | Planner / executor / verifier | Multi − single (95% CI) |
| --- | ---: | ---: | ---: | ---: |
| Answer accuracy vs SQL (answerable) | 20/20 | **36/40 = 90%** [78, 100] | 34/40 = 85% [73, 95] | −5 pts [−20, +10] |
| Strict answer pass (correct value + all tool args match the oracle) | 20/20 | **36/40 = 90%** [78, 100] | 30/40 = 75% [58, 90] | −15 pts [−25, −5] |
| Correct refusals (unanswerable) | n/a | 14/14 = 100% [59, 100]¹ | 14/14 = 100% [59, 100]¹ | 0 |
| Asked to clarify (ambiguous) | n/a | 7/12 = 58% [25, 92] | 6/11 = 55% [17, 91] | −4 pts [−50, +30] |
| Answered instead of declining (refuse + clarify) | n/a | 5/26 = 19% | 5/25 = 20% | +1 pt [−15, +21] |
| Ungrounded numbers (value no tool returned) | 0 | **0/66** [0, 11]¹ | **0/65** [0, 11]¹ | 0 |
| Tool-call validity | 20/20 | 45/49 = 92% | 41/45 = 91% | −1 pt [−6, +5] |
| Overall pass (all categories) | n/a | **57/66 = 86%** [77, 95] | 50/65 = 77% [65, 89] | −9 pts [−19, −0.5] |
| Provider errors (HTTP 503), reported separately | 0 | 0/66 | 1/66 | |
| Latency p50 / p95 | < 0.01 s | **3.99 s / 6.84 s** | 6.33 s / 8.68 s | mean +2.5 s [+1.6, +3.4] |
| Mean tokens per trial | 0 | **1,291** | 2,442 | ×1.89 [1.67, 2.14] |
| Model requests per trial | 0 | 1.74 | 3.69 | |
| List-price cost per 1,000 questions | $0 | **$0.64** | $1.43 | |

¹ All or none of the questions passed, so the bootstrap interval is a single point.
The interval shown is an exact Clopper–Pearson bound over questions (7 or 33).

![Live evaluation: single agent vs multi-agent, with question-level 95% CIs](docs/images/live-evaluation-results.png)

**Why the single agent wins.** On this narrow tool surface, the planner adds a step that
can go wrong and nothing that helps:

- *State names.* Both systems sometimes passed "Karnataka" instead of `KA`. The single
  agent then declined or asked for the code (4 trials). The multi-agent workflow either
  retried with the right code (4 trials: right number, but strict pass fails on the
  rejected first call) or never called the tool and gave a false reason, such as "the
  dataset contains US states only" (2 trials).
- *Misreading answerable questions* happened only in the multi-agent workflow: grouping
  "all statuses" by status, declining "shipped but not yet delivered", and declining
  state `ZZ` (3 trials).
- *Ambiguity.* Both systems guessed revenue for "Give me the total for MH" and "Compare
  performance across months" (5 trials each). The planner's output schema has no
  clarification field.

**How sure is this?** The single agent did better on 7 questions and the multi-agent
workflow on 1 (exact sign test p = 0.07). The overall-pass difference of −9 points has a
bootstrap interval that only just excludes zero ([−19, −0.5]). The difference in *answer
accuracy* (−5 points) is within noise. The clear, robust differences are cost: about
1.9× the tokens and 1.6× the latency, with intervals well away from 1. Neither system
reported a number that its tools had not returned, and both refused all 7 unanswerable
requests.

**Reproduce offline.** `python scripts/run_live_evaluation.py verify` re-scores all 151
recorded trials from their raw answers and tool calls, rebuilds every metric and
interval, and diffs the result against the committed report. CI runs it on every push,
with no API key. Actual spend was $0 (free tier).

The free-tier daily quota stopped the run after 151 of 198 trials. Repeats 1 and 2 are
complete. The 19 trials from repeat 3 are listed separately in the report. See
[docs/LIVE_EVALUATION.md](docs/LIVE_EVALUATION.md) for the protocol, integrity checks,
per-category intervals and error analysis.

## Architecture

```mermaid
flowchart LR
    Q[Question] --> P[ADK planner]
    P --> E[ADK executor]
    E -->|MCP stdio| M[MCP server<br/>allowlisted tools]
    M --> D[(Read-only SQLite)]
    D --> M --> E
    E --> V[ADK verifier]
    V --> R[FastAPI response]
    Q -.->|evaluation only| S[Single ADK agent]
    S -.->|same MCP tools| M
```

`POST /api/analyze` runs the planner → executor → verifier workflow above. The single
agent (dashed) is built in `scripts/evaluate_live.py` with the same model and MCP tools
and is used only by the live evaluation. Details in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Quickstart

Requires Python 3.11.

```bash
git clone https://github.com/sachin2967/google-adk-multi-agent-analyst.git
cd google-adk-multi-agent-analyst
python -m venv .venv && source .venv/bin/activate   # Windows: .\.venv\Scripts\Activate.ps1
make setup data test
make api          # http://127.0.0.1:8040/docs
make dashboard    # Streamlit client on :8540
```

PowerShell equivalent without `make`:

```powershell
python -m venv .venv; .\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
python data/create_db.py
python -m pytest -q
uvicorn api.app:app --host 127.0.0.1 --port 8040
```

`POST /api/metrics` works with no model:

```bash
curl -s -X POST http://127.0.0.1:8040/api/metrics -H 'Content-Type: application/json' \
  -d '{"metric":"revenue","group_by":"category","limit":5}'
```

### Enable the agent endpoint

Run a tool-capable model separately, then set the model before starting the API:

```bash
export ANALYST_MODEL="ollama_chat/qwen3:4b"   # example; quality varies by model
export OLLAMA_BASE_URL="http://localhost:11434"
make api
```

Hosted models need an ADK-supported model ID and the provider credential in the
environment (never in Git). With Docker Compose, copy `.env.example` to `.env`; the
container reaches the host Ollama server. No model is bundled.

## API

| Route | Purpose |
| --- | --- |
| `GET /live` | Process liveness |
| `GET /ready`, `/health` | Configuration and storage checks (provider connectivity is not probed) |
| `GET /api/schema` | Analytics schema description |
| `POST /api/metrics` | Deterministic allowlisted aggregation, no LLM |
| `POST /api/analyze` | Run the ADK workflow; 503 without a model, 429 when busy, 504 on timeout |

## Production-style settings

`APP_ENV=production` requires `ANALYST_API_KEY` (32+ characters); clients send
`X-API-Key` and the Streamlit server reads the key from its environment. The MCP
subprocess does not inherit provider credentials. Responses report model, elapsed time
and provider token counts, not an invented currency cost. Run one worker, bind to
loopback and add TLS, access control and gateway quotas before remote use. See
[docs/OPERATIONS.md](docs/OPERATIONS.md).

## Repository layout

| Path | Responsibility |
| --- | --- |
| `src/agents/` | ADK sequential workflow and the bounded run service |
| `src/tools/mcp_tools.py` | MCP server and allowlisted metric tools |
| `src/sandbox/executor.py` | Fixed dataframe operation registry (no code execution) |
| `src/evaluation/benchmark.py` | Independent-SQL tool regression |
| `src/evaluation/live.py`, `live_report.py` | Deterministic live scorer and report aggregation |
| `scripts/run_live_evaluation.py` | Resumable live evaluation runner and offline report builder |
| `api/` | FastAPI app and request boundary (auth, size limits) |
| `streamlit_app/` | Dashboard that calls the API |
| `data/create_db.py` | Seeded synthetic SQLite fixture (500 customers, 50 products, 1,200 orders) |
| `scripts/run_benchmark.py` | Runs the tool regression |
| `tests/` | API, workflow, tool contract, and evaluation tests |
| `docs/` | Architecture, evaluation, operations |

## Limitations

- Synthetic data; results say nothing about a real business.
- The live evaluation uses a synthetic database, 33 author-written questions, one model
  (Gemini 3.5 Flash-Lite), one provider and temperature 0, with two complete repeats.
  Intervals on the clarify (6 questions) and refuse (7) categories are wide. The
  ambiguity labels and the scorer were written by the same author, with no independent
  labelling. Cost is a list-price estimate from provider-reported tokens. Latency was
  measured on one laptop on the free tier. Concurrency and production scale are
  unmeasured.
- The server cannot answer arbitrary SQL questions by design. Extend it with a narrow,
  parameterized tool plus an independent expected-result test, never model-generated SQL.
- The API defaults to the single MCP-backed agent. Set `ANALYST_STRATEGY=multi`
  for the planner/executor/verifier workflow. The recorded comparison uses a frozen structured
  evaluation prompt. The API uses a reader-facing response prompt.
- No tenant isolation or per-user quotas; the API key is an operator key, not user identity.
- Provider cancellation is best effort and cannot guarantee that billed work stops.

## Roadmap

Complete repeat 3 after the quota resets. Then normalise state names in the tool and
add a clarification path to the planner, and evaluate both on a new frozen set, since
v2 has been seen.

## License

[MIT](LICENSE).
