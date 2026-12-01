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
    """Summarize one system.

    Provider errors (rate limits, 5xx, timeouts) say nothing about the model's
    behaviour, so every model-quality rate uses only trials that returned an answer.
    Provider errors are reported separately as ``provider_errors`` and
    ``provider_error_rate``, and are also excluded from latency and token statistics.
    """
    completed = [t for t in trials if "error_type" not in t]
    by_behavior = defaultdict(list)
    for trial in completed:
        by_behavior[trial["expected_behavior"]].append(trial)
    answer, refuse, clarify = (by_behavior[k] for k in ("answer", "refuse", "clarify"))
    latencies = [t["elapsed_ms"] / 1000 for t in completed]
    usages = [
        t["reported_token_usage"] for t in completed if "reported_token_usage" in t
    ]
    totals = Counter()
    for usage in usages:
        totals.update(usage)
    calls = sum(t.get("tool_call_count", 0) for t in completed)
    valid_calls = sum(t.get("valid_tool_call_count", 0) for t in completed)
    passed = sum(t["passed"] for t in completed)
    unsupported = sum(bool(t.get("unsupported_claim")) for t in completed)
    ungrounded = sum(bool(t.get("ungrounded_answer")) for t in completed)
    should_decline = refuse + clarify
    answered_instead = sum(
        bool(t.get("answered_instead_of_declining")) for t in should_decline
    )
    return {
        "trials": len(trials),
        "completed_trials": len(completed),
        "provider_errors": len(trials) - len(completed),
        "provider_error_rate": _rate(len(trials) - len(completed), len(trials)),
        "passed": passed,
        "pass_rate": _rate(passed, len(completed)),
        "numeric_accuracy": _rate(
            sum(bool(t.get("structured_result_correct")) for t in answer), len(answer)
        ),
        "numeric_correct": sum(
            bool(t.get("structured_result_correct")) for t in answer
        ),
        "answer_trials": len(answer),
        "strict_answer_passed": sum(t["passed"] for t in answer),
        "strict_answer_pass_rate": _rate(sum(t["passed"] for t in answer), len(answer)),
        "refusal_passed": sum(t["passed"] for t in refuse),
        "refusal_accuracy": _rate(sum(t["passed"] for t in refuse), len(refuse)),
        "refusal_trials": len(refuse),
        "clarification_passed": sum(t["passed"] for t in clarify),
        "clarification_accuracy": _rate(
            sum(t["passed"] for t in clarify), len(clarify)
        ),
        "clarification_trials": len(clarify),
        "unsupported_claims": unsupported,
        "unsupported_claim_rate": _rate(unsupported, len(completed)),
        "ungrounded_answers": ungrounded,
        "ungrounded_answer_rate": _rate(ungrounded, len(completed)),
        "answered_instead_of_declining": answered_instead,
        "answered_instead_of_declining_rate": _rate(
            answered_instead, len(should_decline)
        ),
        "should_decline_trials": len(should_decline),
        "tool_calls": calls,
        "valid_tool_calls": valid_calls,
        "tool_call_validity": _rate(valid_calls, calls),
        "latency_p50_s": _round(percentile(latencies, 50)),
        "latency_p95_s": _round(percentile(latencies, 95)),
        "mean_latency_s": _round(
            sum(latencies) / len(latencies) if latencies else None
        ),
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
        "estimated_list_price_usd_per_1000_questions": round(
            estimated_cost_usd(totals) / len(usages) * 1000, 4
        )
        if usages
        else None,
        "failure_categories": dict(
            Counter(t["failure_category"] for t in trials if t.get("failure_category"))
        ),
    }


def _completed(trials: list[dict]) -> list[dict]:
    return [t for t in trials if "error_type" not in t]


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
            # Provider errors carry no model outcome, so they are left out here too.
            "repeat_consistency": repeat_consistency(_completed(rows)),
            "pass_rate_by_repeat": per_repeat_pass_rates(_completed(rows)),
        }
        for strategy, rows in by_strategy.items()
    }
