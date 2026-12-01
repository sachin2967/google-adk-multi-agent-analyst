"""Aggregate scored live trials into report metrics. Pure functions; no provider calls."""

from __future__ import annotations

import math
from collections import Counter, defaultdict

# Gemini 3.5 Flash-Lite Standard paid-tier list prices (USD per 1M tokens), read from
# https://ai.google.dev/gemini-api/docs/pricing on 2026-12-01. Thinking tokens bill as output.
PRICING_USD_PER_MILLION = {"input": 0.30, "output": 2.50}


def percentile(values: list[float], q: float) -> float | None:
    """Linear-interpolation percentile (numpy's default method); None when empty."""
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * q / 100
    low, high = math.floor(position), math.ceil(position)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def estimated_cost_usd(usage: dict, pricing: dict = PRICING_USD_PER_MILLION) -> float:
    output = usage.get("candidate_tokens", 0) + usage.get("thinking_tokens", 0)
    return (
        usage.get("prompt_tokens", 0) * pricing["input"] + output * pricing["output"]
    ) / 1_000_000


def _rate(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


def summarize_strategy(trials: list[dict]) -> dict:
    """Summarize one system. Provider errors count as failures in every accuracy rate."""
    by_behavior = defaultdict(list)
    for trial in trials:
        by_behavior[trial["expected_behavior"]].append(trial)
    answer, refuse, clarify = (by_behavior[k] for k in ("answer", "refuse", "clarify"))
    completed = [t for t in trials if "error_type" not in t]
    latencies = [t["elapsed_ms"] / 1000 for t in completed]
    usages = [
        t["reported_token_usage"] for t in completed if "reported_token_usage" in t
    ]
    totals = Counter()
    for usage in usages:
        totals.update(usage)
    calls = sum(t.get("tool_call_count", 0) for t in completed)
    valid_calls = sum(t.get("valid_tool_call_count", 0) for t in completed)
    return {
        "trials": len(trials),
        "provider_errors": len(trials) - len(completed),
        "passed": sum(t["passed"] for t in trials),
        "pass_rate": _rate(sum(t["passed"] for t in trials), len(trials)),
        "numeric_accuracy": _rate(
            sum(bool(t.get("structured_result_correct")) for t in answer), len(answer)
        ),
        "numeric_correct": sum(
            bool(t.get("structured_result_correct")) for t in answer
        ),
        "answer_trials": len(answer),
        "strict_answer_pass_rate": _rate(sum(t["passed"] for t in answer), len(answer)),
        "refusal_accuracy": _rate(sum(t["passed"] for t in refuse), len(refuse)),
        "refusal_trials": len(refuse),
        "clarification_accuracy": _rate(
            sum(t["passed"] for t in clarify), len(clarify)
        ),
        "clarification_trials": len(clarify),
        "unsupported_claims": sum(bool(t.get("unsupported_claim")) for t in trials),
        "unsupported_claim_rate": _rate(
            sum(bool(t.get("unsupported_claim")) for t in trials), len(trials)
        ),
        "tool_calls": calls,
        "tool_call_validity": _rate(valid_calls, calls),
        "latency_p50_s": _round(percentile(latencies, 50)),
        "latency_p95_s": _round(percentile(latencies, 95)),
        "mean_tokens_per_trial": _round(
            sum(totals.values()) / len(usages) if usages else None, 1
        ),
        "tokens": dict(totals),
        "mean_model_responses_per_trial": _round(
            sum(t.get("model_responses", 0) for t in completed) / len(completed)
            if completed
            else None,
            2,
        ),
        "estimated_list_price_usd": round(estimated_cost_usd(totals), 6),
        "failure_categories": dict(
            Counter(t["failure_category"] for t in trials if t.get("failure_category"))
        ),
    }


def _round(value, digits=3):
    return None if value is None else round(value, digits)


def repeat_consistency(trials: list[dict]) -> dict:
    """How often the repeats of one question agree, per system."""
    groups = defaultdict(list)
    for trial in trials:
        groups[trial["id"]].append(trial)
    complete = {k: v for k, v in groups.items() if len(v) > 1}
    same_outcome = sum(len({t["passed"] for t in v}) == 1 for v in complete.values())
    same_answer = sum(
        len({t.get("answer") for t in v}) == 1 and all("answer" in t for t in v)
        for v in complete.values()
    )
    all_pass = sum(all(t["passed"] for t in v) for v in complete.values())
    any_pass = sum(any(t["passed"] for t in v) for v in complete.values())
    return {
        "questions_with_repeats": len(complete),
        "same_pass_fail_across_repeats": _rate(same_outcome, len(complete)),
        "identical_answer_text_across_repeats": _rate(same_answer, len(complete)),
        "questions_passed_every_repeat": all_pass,
        "questions_passed_any_repeat": any_pass,
    }


def per_repeat_pass_rates(trials: list[dict]) -> list[float | None]:
    by_repeat = defaultdict(list)
    for trial in trials:
        by_repeat[trial.get("repeat", 0)].append(trial["passed"])
    return [_rate(sum(v), len(v)) for _, v in sorted(by_repeat.items())]


def summarize(trials: list[dict]) -> dict:
    by_strategy = defaultdict(list)
    for trial in trials:
        by_strategy[trial["strategy"]].append(trial)
    return {
        strategy: {
            **summarize_strategy(rows),
            "repeat_consistency": repeat_consistency(rows),
            "pass_rate_by_repeat": per_repeat_pass_rates(rows),
        }
        for strategy, rows in by_strategy.items()
    }
