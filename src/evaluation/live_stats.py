"""Question-level uncertainty for the live evaluation. Pure functions; no provider calls.

The repeats of one question are not independent (same prompt, temperature 0), so the
bootstrap resamples *questions*, keeping all of a question's trials together. It is
stratified by expected behaviour, so every replicate keeps the frozen 20/7/6 mix of
answerable, refuse and clarify questions. Each metric is a ratio estimator
(sum of numerators / sum of denominators over the sampled questions), which equals the
headline rate on the original sample.

Paired differences resample the same questions for both systems, so question
difficulty cancels. Percentile intervals are used. When every replicate gives the same
value (for example 14/14 refusals), the bootstrap interval is degenerate, so an exact
question-level bound is added: if all n questions pass, the 95% Clopper-Pearson
interval for the question-level pass probability is [(0.025)^(1/n), 1].
"""

from __future__ import annotations

from collections import defaultdict
from math import comb

import numpy as np

BEHAVIORS = ("answer", "refuse", "clarify")
CONFIDENCE = 0.95
DEFAULT_REPLICATES = 10_000
DEFAULT_SEED = 20261202


def _tokens(trial: dict) -> float:
    return float(sum((trial.get("reported_token_usage") or {}).values()))


# metric -> (eligible(trial), numerator(trial), denominator(trial)); provider-error
# trials are never eligible. Proportions use denominator 1 per eligible trial.
METRICS = {
    "pass_rate": (lambda t: True, lambda t: t["passed"], lambda t: 1),
    "numeric_accuracy": (
        lambda t: t["expected_behavior"] == "answer",
        lambda t: bool(t.get("structured_result_correct")),
        lambda t: 1,
    ),
    "strict_answer_pass_rate": (
        lambda t: t["expected_behavior"] == "answer",
        lambda t: t["passed"],
        lambda t: 1,
    ),
    "refusal_accuracy": (
        lambda t: t["expected_behavior"] == "refuse",
        lambda t: t["passed"],
        lambda t: 1,
    ),
    "clarification_accuracy": (
        lambda t: t["expected_behavior"] == "clarify",
        lambda t: t["passed"],
        lambda t: 1,
    ),
    "answered_instead_of_declining_rate": (
        lambda t: t["expected_behavior"] in ("refuse", "clarify"),
        lambda t: bool(t.get("answered_instead_of_declining")),
        lambda t: 1,
    ),
    "ungrounded_answer_rate": (
        lambda t: True,
        lambda t: bool(t.get("ungrounded_answer")),
        lambda t: 1,
    ),
    "tool_call_validity": (
        lambda t: True,
        lambda t: t.get("valid_tool_call_count", 0),
        lambda t: t.get("tool_call_count", 0),
    ),
    "mean_latency_s": (lambda t: True, lambda t: t["elapsed_ms"] / 1000, lambda t: 1),
    "mean_tokens_per_trial": (
        lambda t: "reported_token_usage" in t,
        _tokens,
        lambda t: 1,
    ),
}
PROPORTIONS = set(METRICS) - {"mean_latency_s", "mean_tokens_per_trial"}
# Ratios (system / reference) are reported for cost metrics.
RATIO_METRICS = ("mean_latency_s", "mean_tokens_per_trial")


def question_table(
    trials: list[dict], case_ids: list[str], metric: str
) -> tuple[np.ndarray, np.ndarray]:
    """Per-question numerator and denominator sums for one system and metric."""
    eligible, numerator, denominator = METRICS[metric]
    index = {cid: i for i, cid in enumerate(case_ids)}
    num, den = np.zeros(len(case_ids)), np.zeros(len(case_ids))
    for trial in trials:
        if "error_type" in trial or trial["id"] not in index or not eligible(trial):
            continue
        num[index[trial["id"]]] += float(numerator(trial))
        den[index[trial["id"]]] += float(denominator(trial))
    return num, den


def stratified_draws(
    strata: dict[str, list[int]], replicates: int, seed: int
) -> dict[str, np.ndarray]:
    """For each stratum, a (replicates x stratum size) matrix of resampled indices."""
    rng = np.random.default_rng(seed)
    draws = {}
    for name in sorted(strata):
        members = np.asarray(strata[name])
        picks = rng.integers(0, len(members), size=(replicates, len(members)))
        draws[name] = members[picks]
    return draws


def _ratio(num: np.ndarray, den: np.ndarray, idx: np.ndarray) -> np.ndarray:
    top, bottom = num[idx].sum(axis=-1), den[idx].sum(axis=-1)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(bottom > 0, top / np.where(bottom > 0, bottom, 1), np.nan)


def _interval(samples: np.ndarray) -> list[float] | None:
    finite = samples[np.isfinite(samples)]
    if finite.size == 0:
        return None
    alpha = (1 - CONFIDENCE) / 2 * 100
    low, high = np.percentile(finite, [alpha, 100 - alpha])
    return [round(float(low), 4), round(float(high), 4)]


def exact_all_or_none_bound(estimate: float, questions: int) -> list[float] | None:
    """Clopper-Pearson 95% interval when every (or no) question succeeded."""
    if questions == 0:
        return None
    edge = ((1 - CONFIDENCE) / 2) ** (1 / questions)
    if estimate == 1:
        return [round(edge, 4), 1.0]
    if estimate == 0:
        return [0.0, round(1 - edge, 4)]
    return None


def _point(num, den, members) -> float | None:
    bottom = den[members].sum()
    return None if bottom == 0 else float(num[members].sum() / bottom)


def _summary(num, den, members, samples) -> dict | None:
    estimate = _point(num, den, members)
    if estimate is None:
        return None
    interval = _interval(samples)
    row = {
        "estimate": round(estimate, 4),
        "ci95": interval,
        "questions": int((den[members] > 0).sum()),
        "denominator": round(float(den[members].sum()), 4),
    }
    return row


def _scope_indices(draws: dict[str, np.ndarray], scope: str) -> np.ndarray:
    if scope == "all":
        return np.concatenate([draws[name] for name in sorted(draws)], axis=1)
    return draws[scope]


def question_bootstrap(
    trials_by_system: dict[str, list[dict]],
    cases: list[dict],
    reference: str = "single",
    metrics_by_system: dict[str, tuple[str, ...]] | None = None,
    replicates: int = DEFAULT_REPLICATES,
    seed: int = DEFAULT_SEED,
) -> dict:
    """Intervals per system, per category, and paired differences vs ``reference``."""
    case_ids = [case["id"] for case in cases]
    strata = defaultdict(list)
    for i, case in enumerate(cases):
        strata[case["expected_behavior"]].append(i)
    draws = stratified_draws(dict(strata), replicates, seed)
    scopes = ["all", *[b for b in BEHAVIORS if b in strata]]
    members = {
        "all": np.arange(len(cases)),
        **{b: np.asarray(strata[b]) for b in strata},
    }
    metrics_by_system = metrics_by_system or {}
    tables = {
        system: {
            metric: question_table(rows, case_ids, metric)
            for metric in metrics_by_system.get(system, tuple(METRICS))
        }
        for system, rows in trials_by_system.items()
    }
    systems: dict = {}
    per_category: dict = {b: {} for b in scopes if b != "all"}
    paired: dict = {}
    for scope in scopes:
        idx = _scope_indices(draws, scope)
        samples = {
            system: {m: _ratio(*nd, idx) for m, nd in metrics.items()}
            for system, metrics in tables.items()
        }
        for system, metrics in tables.items():
            target = systems if scope == "all" else per_category[scope]
            out = target.setdefault(system, {})
            for metric, (num, den) in metrics.items():
                row = _summary(num, den, members[scope], samples[system][metric])
                if row is None:
                    continue
                if (
                    metric in PROPORTIONS
                    and row["ci95"]
                    and row["ci95"][0] == row["ci95"][1]
                ):
                    row["degenerate_bootstrap"] = True
                    row["exact_question_level_ci95"] = exact_all_or_none_bound(
                        row["estimate"], row["questions"]
                    )
                out[metric] = row
            if system == reference or reference not in tables:
                continue
            comparison = paired.setdefault(system, {}).setdefault(scope, {})
            for metric, (num, den) in metrics.items():
                if metric not in tables[reference]:
                    continue
                ref_num, ref_den = tables[reference][metric]
                mine = _point(num, den, members[scope])
                theirs = _point(ref_num, ref_den, members[scope])
                if mine is None or theirs is None:
                    continue
                diff = samples[system][metric] - samples[reference][metric]
                row = {
                    "difference": round(mine - theirs, 4),
                    "ci95": _interval(diff),
                    # Share of replicates in which this system scored below the
                    # reference; near 0 or 1 means the direction is stable.
                    "share_of_replicates_below_reference": round(
                        float(np.mean(diff[np.isfinite(diff)] < 0)), 4
                    ),
                }
                if metric in RATIO_METRICS and theirs:
                    with np.errstate(invalid="ignore", divide="ignore"):
                        ratio = samples[system][metric] / samples[reference][metric]
                    row["ratio"] = round(mine / theirs, 3)
                    row["ratio_ci95"] = _interval(ratio)
                comparison[metric] = row
    return {
        "method": (
            "Percentile bootstrap over questions (all repeats of a question resampled "
            "together), stratified by expected behaviour; paired differences use the "
            "same resampled questions for both systems. Provider errors excluded."
        ),
        "confidence": CONFIDENCE,
        "replicates": replicates,
        "seed": seed,
        "reference_system": reference,
        "systems": systems,
        "per_category": per_category,
        "paired_vs_reference": paired,
    }


def per_question_rates(trials: list[dict], system: str) -> dict[str, tuple[int, int]]:
    """(passes, completed trials) per question for one system; provider errors skipped."""
    out: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for trial in trials:
        if trial["strategy"] != system or "error_type" in trial:
            continue
        out[trial["id"]][0] += bool(trial["passed"])
        out[trial["id"]][1] += 1
    return {k: (v[0], v[1]) for k, v in out.items()}


def sign_test(
    trials: list[dict], case_ids: list[str], system: str, reference: str
) -> dict:
    """Exact two-sided sign test on questions where the per-question pass rates differ."""
    mine, theirs = (
        per_question_rates(trials, system),
        per_question_rates(trials, reference),
    )
    better = worse = 0
    for cid in case_ids:
        if (
            cid not in mine
            or cid not in theirs
            or not mine[cid][1]
            or not theirs[cid][1]
        ):
            continue
        a = mine[cid][0] * theirs[cid][1]
        b = theirs[cid][0] * mine[cid][1]
        better += a > b
        worse += a < b
    discordant = better + worse
    tail = sum(comb(discordant, k) for k in range(min(better, worse) + 1))
    return {
        f"questions_{system}_better": better,
        f"questions_{reference}_better": worse,
        "two_sided_sign_test_p": round(min(1.0, 2 * tail / 2**discordant), 4)
        if discordant
        else None,
    }
