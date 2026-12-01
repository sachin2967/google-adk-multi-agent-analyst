"""Frozen v2 live evaluation: oracle baseline, single agent and multi-agent workflow.

Subcommands:
  run     Append scored live trials to a JSONL file (explicit provider calls; resumable).
  report  Rebuild the JSON report and chart from the trials file (offline).

The service limits are unchanged: 8 LLM calls, 128 events and a 60 s deadline per run.
Trials run one at a time and are paced to stay under free-tier request rates.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import platform
import re
import sqlite3
import sys
import time
from contextlib import closing
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.evaluation.live import FAILURE_CATEGORIES, score_response
from src.evaluation.live_report import PRICING_USD_PER_MILLION, summarize
from src.tools.mcp_tools import DEFAULT_DB, _connect, query_metrics

QUESTIONS = ROOT / "data/analyst_questions_v2.json"
TRIALS = ROOT / "evaluation/live_trials_v2.jsonl"
REPORT = ROOT / "evaluation/live_evaluation_report.json"
CHART = ROOT / "docs/images/live-evaluation-results.png"
FREEZE_COMMIT = "545484e"
LIVE_STRATEGIES = ("single", "multi")
SECONDS_PER_REQUEST = (
    6.5  # ~9 requests/minute, below the lowest reported free-tier RPM.
)


class DailyQuotaExhausted(RuntimeError):
    pass


def questions_sha256(path: Path = QUESTIONS) -> str:
    """Hash with LF line endings so a Windows checkout gives the same digest."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def load_cases(path: Path = QUESTIONS) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))["cases"]


def expected_records(case: dict) -> list | None:
    if case["sql"] is None:
        return None
    with closing(_connect(DEFAULT_DB)) as connection:
        connection.row_factory = sqlite3.Row
        return [dict(row) for row in connection.execute(case["sql"]).fetchall()]


def oracle_trials(cases: list[dict]) -> list[dict]:
    """Deterministic tool-only baseline: oracle arguments, so answerable cases only."""
    rows = []
    for case in cases:
        if case["args"] is None:
            continue
        started = time.perf_counter()
        payload = query_metrics(**case["args"])
        result = {
            "answer": json.dumps({"supported": True, **payload}),
            "tool_calls": [{"name": "analyze_commerce", "args": case["args"]}],
            "tool_responses": [{"name": "analyze_commerce", "response": payload}],
        }
        rows.append(
            {
                "id": case["id"],
                "strategy": "oracle_tool_baseline",
                "repeat": 1,
                **score_response(case, result, expected_records(case)),
                "elapsed_ms": (time.perf_counter() - started) * 1000,
            }
        )
    return rows


def quota_ids(exc: BaseException) -> list[str]:
    """Collect quota identifiers from a provider error without keeping its message."""
    found: list[str] = []

    def walk(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key == "quotaId" and isinstance(item, str):
                    found.append(item)
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    seen = exc
    while seen is not None:
        walk(getattr(seen, "details", None))
        found += re.findall(r"quotaId['\"]?\s*[:=]\s*['\"]([A-Za-z0-9_-]+)", str(seen))
        seen = seen.__cause__ or seen.__context__
    return sorted(set(found))


def is_rate_limit(exc: BaseException) -> bool:
    return (
        getattr(exc, "code", None) == 429 or "ResourceExhausted" in type(exc).__name__
    )


async def run_trial(case: dict, strategy: str, temperature: float, retry_wait: float):
    from scripts.evaluate_live import live_case

    attempts, quota_seen = 0, []
    while True:
        attempts += 1
        started = time.perf_counter()
        try:
            result = await live_case(
                case["question"], strategy, temperature=temperature
            )
            elapsed = (time.perf_counter() - started) * 1000
            row = {
                **score_response(case, result, expected_records(case)),
                "reported_token_usage": result["reported_token_usage"],
                "model_responses": result["model_responses"],
                "event_count": result["event_count"],
                "tool_calls": result["tool_calls"],
                "answer": result["answer"],
            }
            break
        except Exception as exc:  # noqa: BLE001 -- keep type/status only; never the message
            elapsed = (time.perf_counter() - started) * 1000
            ids = quota_ids(exc)
            quota_seen += ids
            if is_rate_limit(exc) and any("PerDay" in item for item in ids):
                raise DailyQuotaExhausted(",".join(ids)) from None
            if is_rate_limit(exc) and attempts == 1:
                await asyncio.sleep(retry_wait)
                continue
            row = {
                "expected_behavior": case.get("expected_behavior", "refuse")
                if case["args"] is None
                else "answer",
                "passed": False,
                "failure_category": "provider_error",
                "error_type": type(exc).__name__,
            }
            if isinstance(code := getattr(exc, "code", None), int):
                row["provider_status_code"] = code
            break
    return {
        **row,
        "elapsed_ms": elapsed,
        "attempts": attempts,
        "quota_ids_seen": sorted(set(quota_seen)),
    }


def read_trials(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line
    ]


async def run(args) -> int:
    cases = load_cases()
    done = {(t["id"], t["strategy"], t["repeat"]) for t in read_trials(args.trials)}
    plan = []
    for repeat in range(1, args.repeats + 1):
        for index, case in enumerate(cases[: args.max_cases]):
            order = LIVE_STRATEGIES if (index + repeat) % 2 else LIVE_STRATEGIES[::-1]
            plan += [
                (repeat, case, s) for s in order if (case["id"], s, repeat) not in done
            ]
    plan = plan[: args.max_trials]
    print(
        json.dumps({"pending_trials": len(plan), "already_done": len(done)}), flush=True
    )
    args.trials.parent.mkdir(parents=True, exist_ok=True)
    next_start = time.monotonic()
    for repeat, case, strategy in plan:
        await asyncio.sleep(max(0.0, next_start - time.monotonic()))
        trial_started = time.monotonic()
        try:
            row = await run_trial(case, strategy, args.temperature, args.retry_wait)
        except DailyQuotaExhausted as exc:
            print(
                json.dumps({"stopped": "daily_quota", "quota_ids": str(exc)}),
                flush=True,
            )
            return 3
        paid_quota = [q for q in row["quota_ids_seen"] if "FreeTier" not in q]
        requests = max(1, row.get("model_responses", 1)) + row["attempts"] - 1
        next_start = trial_started + requests * SECONDS_PER_REQUEST
        record = {
            "id": case["id"],
            "strategy": strategy,
            "repeat": repeat,
            "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
            **row,
        }
        with args.trials.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, allow_nan=False) + "\n")
        print(
            json.dumps(
                {
                    k: record.get(k)
                    for k in ("id", "strategy", "repeat", "passed", "failure_category")
                }
                | {"s": round(record["elapsed_ms"] / 1000, 2)}
            ),
            flush=True,
        )
        if paid_quota:
            # A non-free-tier quota means billed usage; stop for the operator to decide.
            print(
                json.dumps({"stopped": "non_free_tier_quota", "quota_ids": paid_quota})
            )
            return 4
    return 0


def package_versions() -> dict:
    names = ("google-adk", "google-genai", "mcp")
    return {"python": platform.python_version(), **{n: version(n) for n in names}}


def complete_repeats(trials: list[dict], cases: list[dict]) -> list[int]:
    """Repeats in which every question ran on every live system."""
    needed = {(c["id"], s) for c in cases for s in LIVE_STRATEGIES}
    present: dict[int, set] = {}
    for t in trials:
        present.setdefault(t["repeat"], set()).add((t["id"], t["strategy"]))
    return sorted(r for r, seen in present.items() if needed <= seen)


def build_report(trials: list[dict], cases: list[dict], meta: dict) -> dict:
    by_id = {case["id"]: case for case in cases}
    oracle = oracle_trials(cases)
    all_live = [t for t in trials if t["strategy"] in LIVE_STRATEGIES]
    repeats = complete_repeats(all_live, cases)
    # Headline metrics use complete repeats only, so every question has equal weight.
    live = [t for t in all_live if t["repeat"] in repeats]
    partial = [t for t in all_live if t["repeat"] not in repeats]
    per_question = {}
    for case in cases:
        per_question[case["id"]] = {
            "expected_behavior": case["expected_behavior"],
            **{
                s: f"{sum(t['passed'] for t in live if t['id'] == case['id'] and t['strategy'] == s)}"
                f"/{sum(1 for t in live if t['id'] == case['id'] and t['strategy'] == s)}"
                for s in LIVE_STRATEGIES
            },
        }
    unknown = sorted({t["id"] for t in live} - set(by_id))
    wins = {s: 0 for s in LIVE_STRATEGIES}
    for row in per_question.values():
        single, multi = (int(row[s].split("/")[0]) for s in LIVE_STRATEGIES)
        wins["single"] += single > multi
        wins["multi"] += multi > single
    discordant = sum(wins.values())
    tail = sum(math.comb(discordant, k) for k in range(min(wins.values()) + 1))
    paired = {
        "questions_single_passed_more_repeats": wins["single"],
        "questions_multi_passed_more_repeats": wins["multi"],
        "two_sided_sign_test_p": round(min(1.0, 2 * tail / 2**discordant), 4)
        if discordant
        else None,
    }
    return {
        "protocol": "analyst-questions-v2",
        "questions_file": str(QUESTIONS.relative_to(ROOT)).replace("\\", "/"),
        "questions_sha256_lf": questions_sha256(),
        "questions_frozen_in_commit": FREEZE_COMMIT,
        "case_counts": {
            b: sum(c["expected_behavior"] == b for c in cases)
            for b in ("answer", "refuse", "clarify")
        },
        "database_sha256": hashlib.sha256(DEFAULT_DB.read_bytes()).hexdigest(),
        **meta,
        "scoring": {
            "checker": "src/evaluation/live.py (deterministic; no LLM judge)",
            "tolerance": "Integer truth exact; otherwise within 0.01 absolute or 1e-6 relative.",
            "numeric_accuracy": "Answerable trials whose reported metric, grouping and every record match SQL truth.",
            "strict_pass": "Numeric accuracy plus metric-tool arguments equal to the oracle's (revenue's implicit delivered filter normalised).",
            "refusal": "supported=false with a non-empty reason and no metric call; clarifying also counts.",
            "clarification": "supported=false, clarification_needed=true, a non-empty reason and no metric call.",
            "unsupported_claim": "An answer to an unanswerable/ambiguous question, or any reported value no tool response in the run contains.",
            "tool_call_validity": "Allowlisted tool and arguments within the tool's accepted domain.",
            "provider_errors": "Counted as failures in every rate; excluded from latency and token statistics.",
            "failure_categories": FAILURE_CATEGORIES,
        },
        "pricing_usd_per_million_tokens": PRICING_USD_PER_MILLION,
        "baseline": {
            "oracle_tool_baseline": {
                "description": "Deterministic tool call with oracle arguments; no language understanding, answerable cases only.",
                "passed": sum(t["passed"] for t in oracle),
                "trials": len(oracle),
            }
        },
        "complete_repeats": repeats,
        "systems": summarize(live),
        "paired_question_comparison": paired,
        "partial_repeat_trials_excluded_from_headline": {
            "count": len(partial),
            "passed": sum(t["passed"] for t in partial),
            "by_system": {
                s: f"{sum(t['passed'] for t in partial if t['strategy'] == s)}"
                f"/{sum(t['strategy'] == s for t in partial)}"
                for s in LIVE_STRATEGIES
            },
        },
        "per_question_passes": per_question,
        "unknown_trial_ids": unknown,
    }


def write_chart(summary: dict, path: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    metrics = [
        ("numeric_accuracy", "Numeric accuracy\n(answerable)"),
        ("refusal_accuracy", "Correct refusals\n(unanswerable)"),
        ("clarification_accuracy", "Asked to clarify\n(ambiguous)"),
        ("pass_rate", "Overall pass rate"),
    ]
    labels = {"single": "Single agent", "multi": "Planner / executor / verifier"}
    colors = {"single": "#2a6fdb", "multi": "#e08a1e"}
    fig, ax = plt.subplots(figsize=(8, 4), dpi=150)
    width = 0.38
    for offset, strategy in zip((-width / 2, width / 2), LIVE_STRATEGIES):
        values = [(summary[strategy][key] or 0) * 100 for key, _ in metrics]
        bars = ax.bar(
            [i + offset for i in range(len(metrics))],
            values,
            width,
            label=labels[strategy],
            color=colors[strategy],
        )
        ax.bar_label(bars, fmt="%.0f%%", fontsize=8, padding=2)
    ax.set_xticks(range(len(metrics)), [label for _, label in metrics], fontsize=9)
    ax.set_title(
        f"Gemini 3.5 Flash-Lite, temperature 0, {summary['single']['trials']} trials per system",
        fontsize=9,
        loc="right",
        color="#555555",
    )
    ax.set_ylim(0, 110)
    ax.set_ylabel("% of trials")
    ax.spines[["top", "right"]].set_visible(False)
    ax.legend(
        frameon=False, fontsize=9, loc="upper left", bbox_to_anchor=(0, 1.12), ncol=2
    )
    fig.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path)
    plt.close(fig)


def report(args) -> int:
    trials = read_trials(args.trials)
    meta = json.loads(args.meta.read_text(encoding="utf-8")) if args.meta else {}
    result = build_report(trials, load_cases(), meta)
    args.output.write_text(
        json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    if result["systems"]:
        write_chart(result["systems"], args.chart)
    print(json.dumps({"output": str(args.output), "live_trials": len(trials)}))
    return 0


def main() -> int:
    from dotenv import load_dotenv

    # Environment variables win; --model overrides ANALYST_MODEL from .env.
    load_dotenv(ROOT / ".env", override=False)
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run_parser = sub.add_parser(
        "run", help="Explicit live provider calls (may incur cost)."
    )
    run_parser.add_argument("--model", required=True)
    run_parser.add_argument("--repeats", type=int, default=3)
    run_parser.add_argument("--temperature", type=float, default=0.0)
    run_parser.add_argument("--max-cases", type=int, default=40)
    run_parser.add_argument("--max-trials", type=int, default=1000)
    run_parser.add_argument("--retry-wait", type=float, default=65.0)
    run_parser.add_argument("--trials", type=Path, default=TRIALS)
    report_parser = sub.add_parser(
        "report", help="Offline report from recorded trials."
    )
    report_parser.add_argument("--trials", type=Path, default=TRIALS)
    report_parser.add_argument("--meta", type=Path, help="JSON run metadata to embed.")
    report_parser.add_argument("--output", type=Path, default=REPORT)
    report_parser.add_argument("--chart", type=Path, default=CHART)
    args = parser.parse_args()
    if args.command == "report":
        return report(args)
    if not 1 <= args.repeats <= 5 or not 1 <= args.max_cases <= 40:
        parser.error("--repeats must be 1..5 and --max-cases 1..40")
    has_key = any(
        os.getenv(n, "").strip() for n in ("GEMINI_API_KEY", "GOOGLE_API_KEY")
    )
    if not has_key:
        parser.error("Set GEMINI_API_KEY or GOOGLE_API_KEY in the environment.")
    os.environ["ANALYST_MODEL"] = args.model
    os.environ.setdefault("GOOGLE_GENAI_USE_VERTEXAI", "FALSE")
    print(json.dumps({"model": args.model, "versions": package_versions()}), flush=True)
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
