"""Offline tests for question-level bootstrap intervals and paired comparisons."""

import numpy as np
import pytest

from scripts.run_live_evaluation import (
    META,
    TRIALS,
    complete_repeats,
    load_cases,
    read_trials,
    rebuild,
    rescore_trials,
)
from src.evaluation.live_report import summarize
from src.evaluation.live_stats import (
    exact_all_or_none_bound,
    question_bootstrap,
    question_table,
    sign_test,
    stratified_draws,
)

CASES = [
    {"id": "a1", "expected_behavior": "answer"},
    {"id": "a2", "expected_behavior": "answer"},
    {"id": "a3", "expected_behavior": "answer"},
    {"id": "a4", "expected_behavior": "answer"},
    {"id": "r1", "expected_behavior": "refuse"},
    {"id": "r2", "expected_behavior": "refuse"},
]
PASSES = {"a1": True, "a2": False, "a3": True, "a4": True, "r1": True, "r2": True}


def make_trials(strategy="single", repeats=2, passes=PASSES):
    rows = []
    for case in CASES:
        for repeat in range(1, repeats + 1):
            rows.append(
                {
                    "id": case["id"],
                    "strategy": strategy,
                    "repeat": repeat,
                    "expected_behavior": case["expected_behavior"],
                    "passed": passes[case["id"]],
                    "structured_result_correct": passes[case["id"]]
                    if case["expected_behavior"] == "answer"
                    else None,
                    "elapsed_ms": 1000,
                }
            )
    return rows


def boot(trials_by_system, **kwargs):
    return question_bootstrap(
        trials_by_system, CASES, replicates=2000, seed=7, **kwargs
    )


def test_interval_resamples_questions_so_extra_repeats_do_not_narrow_it():
    # Identical repeats add no information. A trial-level bootstrap would shrink the
    # interval by sqrt(10); resampling questions leaves it unchanged.
    two = boot({"single": make_trials(repeats=2)})["systems"]["single"]["pass_rate"]
    twenty = boot({"single": make_trials(repeats=20)})["systems"]["single"]["pass_rate"]
    assert two["estimate"] == twenty["estimate"] == pytest.approx(5 / 6, abs=1e-4)
    assert two["ci95"] == twenty["ci95"]
    assert two["questions"] == 6


def test_draws_are_stratified_by_expected_behaviour():
    strata = {"answer": [0, 1, 2, 3], "refuse": [4, 5]}
    draws = stratified_draws(strata, replicates=500, seed=1)
    assert draws["answer"].shape == (500, 4) and draws["refuse"].shape == (500, 2)
    assert set(np.unique(draws["answer"])) <= {0, 1, 2, 3}
    assert set(np.unique(draws["refuse"])) <= {4, 5}


def test_bootstrap_is_deterministic_for_a_seed():
    trials = {"single": make_trials()}
    assert boot(trials) == boot(trials)


def test_identical_systems_have_a_zero_paired_difference():
    result = boot({"single": make_trials(), "multi": make_trials("multi")})
    paired = result["paired_vs_reference"]["multi"]["all"]["pass_rate"]
    assert paired["difference"] == 0 and paired["ci95"] == [0.0, 0.0]


def test_paired_difference_reflects_a_worse_system():
    worse = {**PASSES, "a1": False, "a3": False}
    result = boot(
        {"single": make_trials(), "multi": make_trials("multi", passes=worse)}
    )
    paired = result["paired_vs_reference"]["multi"]["answer"]["numeric_accuracy"]
    assert paired["difference"] == pytest.approx(-0.5)
    assert paired["ci95"][1] <= 0
    assert paired["share_of_replicates_below_reference"] > 0.5


def test_all_pass_category_gets_an_exact_question_level_bound():
    row = boot({"single": make_trials()})["per_category"]["refuse"]["single"][
        "pass_rate"
    ]
    assert row["ci95"] == [1.0, 1.0] and row["degenerate_bootstrap"]
    assert row["exact_question_level_ci95"] == [round(0.025**0.5, 4), 1.0]
    assert exact_all_or_none_bound(1.0, 7) == [0.5904, 1.0]
    assert exact_all_or_none_bound(0.0, 33) == [0.0, 0.1058]
    assert exact_all_or_none_bound(0.5, 10) is None


def test_provider_errors_are_left_out_of_question_tables():
    trials = make_trials()
    trials.append({**trials[0], "passed": False, "error_type": "ServerError"})
    num, den = question_table(trials, [c["id"] for c in CASES], "pass_rate")
    assert den[0] == 2 and num[0] == 2


def test_sign_test_compares_rates_when_completed_counts_differ():
    single = make_trials()
    multi = make_trials("multi")
    multi[2] = {**multi[2], "error_type": "ServerError", "passed": False}  # a2 r1
    multi[3] = {**multi[3], "passed": True}  # a2 r2 now passes: 1/1 vs 0/2
    result = sign_test(single + multi, [c["id"] for c in CASES], "multi", "single")
    assert result["questions_multi_better"] == 1
    assert result["questions_single_better"] == 0
    assert result["two_sided_sign_test_p"] == 1.0


def test_bootstrap_point_estimates_equal_the_headline_rates():
    cases = load_cases()
    rescored, _ = rescore_trials(read_trials(TRIALS), cases)
    repeats = complete_repeats(rescored, cases)
    live = [t for t in rescored if t["repeat"] in repeats]
    headline = summarize(live)
    by_system = {s: [t for t in live if t["strategy"] == s] for s in headline}
    result = question_bootstrap(by_system, cases, replicates=200)
    for system, metrics in headline.items():
        for metric in ("pass_rate", "numeric_accuracy", "clarification_accuracy"):
            assert result["systems"][system][metric]["estimate"] == metrics[metric]
            low, high = result["systems"][system][metric]["ci95"]
            assert low <= metrics[metric] <= high


def test_report_includes_intervals_paired_and_per_category_results():
    report, mismatches = rebuild(TRIALS, META)
    assert mismatches == []
    uncertainty = report["uncertainty"]
    assert set(uncertainty["systems"]) == {"single", "multi", "oracle_tool_baseline"}
    assert set(uncertainty["per_category"]) == {"answer", "refuse", "clarify"}
    assert set(uncertainty["paired_vs_reference"]) == {"multi", "oracle_tool_baseline"}
    assert uncertainty["reference_system"] == "single"
    assert report["systems"]["multi"]["provider_errors"] == 1


def test_committed_report_is_reproduced_exactly_from_the_raw_trials(capsys):
    from types import SimpleNamespace

    from scripts.run_live_evaluation import REPORT, verify

    args = SimpleNamespace(trials=TRIALS, meta=META, report=REPORT)
    assert verify(args) == 0, capsys.readouterr().out
