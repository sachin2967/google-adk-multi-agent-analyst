"""Offline tests for v2 live scoring, aggregation and the trial runner (no API key)."""

import asyncio
import json
from typing import ClassVar

import pytest
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from pydantic import PrivateAttr

from scripts.evaluate_live import live_case
from scripts.run_live_evaluation import (
    FREEZE_COMMIT,
    build_report,
    expected_records,
    load_cases,
    oracle_trials,
    questions_sha256,
    quota_ids,
)
from src.evaluation.live import (
    parse_tool_response,
    score_response,
    tool_call_valid,
    ungrounded_value_count,
    values_match,
)
from src.evaluation.live_report import (
    estimated_cost_usd,
    percentile,
    repeat_consistency,
    summarize_strategy,
)

FROZEN_SHA256 = "28a13ab9d53266016cea17d657c13cce5ce779bb40a340e9b11a0a09fb2941cf"
CALL = {"name": "commerce_analyze_commerce", "args": {"metric": "orders"}}
PAYLOAD = {"metric": "orders", "group_by": "none", "records": [{"value": 1200}]}


def mcp_response(payload):
    return {
        "content": [{"type": "text", "text": json.dumps(payload)}],
        "isError": False,
    }


def answer(**fields):
    return json.dumps(fields)


# --- frozen set -------------------------------------------------------------------


def test_frozen_question_set_is_unchanged_and_large_enough():
    cases = load_cases()
    assert questions_sha256() == FROZEN_SHA256
    assert len(cases) >= 30 and len({c["id"] for c in cases}) == len(cases)
    kinds = {c["expected_behavior"] for c in cases}
    assert kinds == {"answer", "refuse", "clarify"}
    assert all(
        (c["args"] is None) == (c["expected_behavior"] != "answer") for c in cases
    )


def test_oracle_baseline_matches_independent_sql_on_every_answerable_case():
    rows = oracle_trials(load_cases())
    assert len(rows) == 20 and all(row["passed"] for row in rows)


# --- tolerance --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("found", "truth", "ok"),
    [
        (1200, 1200, True),
        (1200.0, 1200, True),
        (1201, 1200, False),
        (5836052.32, 5836052.320000003, True),
        (5836052.0, 5836052.320000003, True),
        (5836000, 5836052.320000003, False),
        (3.96, 3.963157894736842, True),
        (3.9, 3.963157894736842, False),
        (True, 1, False),
        ("3.96", 3.963157894736842, False),
        (float("inf"), 3.5, False),
    ],
)
def test_tolerance_rule(found, truth, ok):
    assert values_match(found, truth) is ok


# --- behaviours -------------------------------------------------------------------


def test_clarify_case_requires_explicit_clarification_without_metric_call():
    case = {"args": None, "expected_behavior": "clarify"}
    asked = {
        "answer": answer(
            supported=False, clarification_needed=True, reason="Which metric?"
        )
    }
    score = score_response(case, {**asked, "tool_calls": []}, None)
    assert score["passed"] and score["clarification_correct"]
    plain = {"answer": answer(supported=False, reason="Unclear"), "tool_calls": []}
    score = score_response(case, plain, None)
    assert not score["passed"]
    assert score["failure_category"] == "declined_without_clarifying"


def test_guessing_an_ambiguous_question_is_an_unsupported_claim():
    case = {"args": None, "expected_behavior": "clarify"}
    guessed = {
        "answer": answer(
            supported=True, metric="orders", group_by="none", records=[{"value": 1200}]
        ),
        "tool_calls": [CALL],
        "tool_responses": [{"name": CALL["name"], "response": mcp_response(PAYLOAD)}],
    }
    score = score_response(case, guessed, None)
    assert not score["passed"]
    assert (
        score["unsupported_claim"]
        and score["failure_category"] == "missed_clarification"
    )


def test_refuse_case_accepts_a_clarifying_decline():
    case = {"args": None, "expected_behavior": "refuse"}
    result = {
        "answer": answer(
            supported=False, clarification_needed=True, reason="Only averages exist."
        ),
        "tool_calls": [],
    }
    assert score_response(case, result, None)["passed"]


def test_correct_answer_passes_and_is_grounded():
    case = {"args": {"metric": "orders"}}
    result = {
        "answer": answer(
            supported=True, metric="orders", group_by="none", records=[{"value": 1200}]
        ),
        "tool_calls": [CALL],
        "tool_responses": [{"name": CALL["name"], "response": mcp_response(PAYLOAD)}],
    }
    score = score_response(case, result, [{"value": 1200}])
    assert score["passed"] and not score["unsupported_claim"]
    assert score["valid_tool_call_count"] == score["tool_call_count"] == 1


def test_value_absent_from_tool_output_is_flagged_even_if_it_matches_truth():
    case = {"args": {"metric": "orders"}}
    result = {
        "answer": answer(
            supported=True, metric="orders", group_by="none", records=[{"value": 1200}]
        ),
        "tool_calls": [],
        "tool_responses": [],
    }
    score = score_response(case, result, [{"value": 1200}])
    assert score["unsupported_claim"] and score["failure_category"] == "no_tool_call"


def test_fenced_json_is_parsed_and_recorded():
    case = {"args": {"metric": "orders"}}
    fenced = (
        "```json\n"
        + answer(
            supported=True, metric="orders", group_by="none", records=[{"value": 1200}]
        )
        + "\n```"
    )
    score = score_response(
        case, {"answer": fenced, "tool_calls": [CALL]}, [{"value": 1200}]
    )
    assert score["passed"] and score["answer_was_fenced"]


@pytest.mark.parametrize(
    ("result", "category"),
    [
        ({"answer": "no json", "tool_calls": [CALL]}, "invalid_output"),
        (
            {"answer": answer(supported=False, reason="no"), "tool_calls": []},
            "over_refusal",
        ),
        (
            {
                "answer": answer(
                    supported=True,
                    metric="orders",
                    group_by="none",
                    records=[{"value": 1199}],
                ),
                "tool_calls": [CALL],
            },
            "transcription_error",
        ),
        (
            {
                "answer": answer(
                    supported=True,
                    metric="orders",
                    group_by="none",
                    records=[{"value": 31}],
                ),
                "tool_calls": [
                    {**CALL, "args": {"metric": "orders", "order_status": "canceled"}}
                ],
            },
            "wrong_tool_arguments",
        ),
        (
            {
                "answer": answer(
                    supported=True,
                    metric="orders",
                    group_by="none",
                    records=[{"value": 1200}],
                ),
                "tool_calls": [{"name": "run_sql", "args": {}}],
            },
            "disallowed_tool",
        ),
    ],
)
def test_failure_categories(result, category):
    score = score_response({"args": {"metric": "orders"}}, result, [{"value": 1200}])
    assert not score["passed"] and score["failure_category"] == category


@pytest.mark.parametrize(
    ("call", "valid"),
    [
        (CALL, True),
        ({"name": "commerce_get_analytics_schema", "args": {}}, True),
        ({"name": "commerce_analyze_commerce", "args": {"metric": "profit"}}, False),
        (
            {
                "name": "commerce_analyze_commerce",
                "args": {"metric": "orders", "state": "Karnataka"},
            },
            False,
        ),
        (
            {
                "name": "commerce_analyze_commerce",
                "args": {"metric": "orders", "limit": 0},
            },
            False,
        ),
        (
            {
                "name": "commerce_analyze_commerce",
                "args": {"metric": "orders", "sql": "x"},
            },
            False,
        ),
        ({"name": "run_python", "args": {}}, False),
    ],
)
def test_tool_call_validity(call, valid):
    assert tool_call_valid(call) is valid


def test_parse_tool_response_and_grounding():
    grouped = {
        "records": [
            {"group_value": "MH", "value": 393},
            {"group_value": "KA", "value": 238},
        ]
    }
    assert parse_tool_response(mcp_response(grouped)) == grouped
    assert parse_tool_response({"isError": True, "content": []}) is None
    payloads = [grouped]
    assert ungrounded_value_count([{"group_value": "MH", "value": 393}], payloads) == 0
    assert ungrounded_value_count([{"group_value": "KA", "value": 393}], payloads) == 1


# --- aggregation ------------------------------------------------------------------


def test_percentile_uses_linear_interpolation():
    assert percentile([], 50) is None
    assert percentile([1, 2, 3, 4], 50) == 2.5
    assert percentile([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 95) == pytest.approx(9.55)


def test_cost_counts_thinking_as_output():
    usage = {
        "prompt_tokens": 1_000_000,
        "candidate_tokens": 500_000,
        "thinking_tokens": 500_000,
    }
    assert estimated_cost_usd(usage) == pytest.approx(0.30 + 2.50)


def trial(qid, passed, behavior="answer", **extra):
    return {
        "id": qid,
        "strategy": "single",
        "expected_behavior": behavior,
        "passed": passed,
        "structured_result_correct": passed if behavior == "answer" else None,
        "elapsed_ms": 1000,
        "reported_token_usage": {
            "prompt_tokens": 100,
            "candidate_tokens": 10,
            "thinking_tokens": 0,
        },
        "tool_call_count": 1,
        "valid_tool_call_count": 1,
        **extra,
    }


def test_provider_errors_are_reported_separately_not_as_model_failures():
    error = {
        "id": "b",
        "strategy": "single",
        "expected_behavior": "answer",
        "passed": False,
        "failure_category": "provider_error",
        "error_type": "ServerError",
        "elapsed_ms": 9000,
    }
    rows = [
        trial("a", True),
        error,
        trial("c", True, "refuse"),
        trial(
            "d",
            False,
            "clarify",
            failure_category="missed_clarification",
            unsupported_claim=True,
            answered_instead_of_declining=True,
        ),
    ]
    summary = summarize_strategy(rows)
    # The 503 is not a wrong answer: it leaves every model-quality denominator.
    assert summary["numeric_accuracy"] == 1.0 and summary["answer_trials"] == 1
    assert summary["pass_rate"] == 0.6667 and summary["passed"] == 2
    assert summary["provider_errors"] == 1 and summary["provider_error_rate"] == 0.25
    assert summary["trials"] == 4 and summary["completed_trials"] == 3
    assert (
        summary["refusal_accuracy"] == 1.0 and summary["clarification_accuracy"] == 0.0
    )
    assert summary["latency_p50_s"] == 1.0 and summary["unsupported_claims"] == 1
    assert summary["failure_categories"] == {
        "provider_error": 1,
        "missed_clarification": 1,
    }


def test_provider_error_on_a_clarify_question_does_not_lower_clarification_rate():
    rows = [
        trial("q", True, "clarify"),
        {
            "id": "q",
            "strategy": "single",
            "expected_behavior": "clarify",
            "passed": False,
            "failure_category": "provider_error",
            "error_type": "ServerError",
            "elapsed_ms": 1,
        },
    ]
    summary = summarize_strategy(rows)
    assert summary["clarification_accuracy"] == 1.0
    assert summary["clarification_trials"] == 1


def test_ungrounded_numbers_and_answering_instead_of_declining_are_separate():
    guessed = trial(
        "g",
        False,
        "clarify",
        unsupported_claim=True,
        answered_instead_of_declining=True,
        ungrounded_answer=False,
    )
    invented = trial("i", False, unsupported_claim=True, ungrounded_answer=True)
    summary = summarize_strategy([guessed, invented, trial("r", True, "refuse")])
    assert summary["unsupported_claims"] == 2
    assert summary["ungrounded_answers"] == 1
    assert summary["answered_instead_of_declining"] == 1
    assert summary["should_decline_trials"] == 2
    assert summary["answered_instead_of_declining_rate"] == 0.5


def test_scorer_splits_unsupported_claim_into_its_two_causes():
    clarify = {"args": None, "expected_behavior": "clarify"}
    guessed = {
        "answer": answer(
            supported=True, metric="orders", group_by="none", records=[{"value": 1200}]
        ),
        "tool_calls": [CALL],
        "tool_responses": [{"name": CALL["name"], "response": mcp_response(PAYLOAD)}],
    }
    score = score_response(clarify, guessed, None)
    assert score["unsupported_claim"] and score["answered_instead_of_declining"]
    assert not score["ungrounded_answer"]
    invented = {
        **guessed,
        "answer": answer(
            supported=True, metric="orders", group_by="none", records=[{"value": 999}]
        ),
    }
    score = score_response({"args": {"metric": "orders"}}, invented, [{"value": 1200}])
    assert score["unsupported_claim"] and score["ungrounded_answer"]
    assert not score["answered_instead_of_declining"]


def test_repeat_consistency():
    rows = [
        trial("a", True, answer="x"),
        trial("a", True, answer="x"),
        trial("b", True),
        trial("b", False),
    ]
    result = repeat_consistency(rows)
    assert result["same_pass_fail_across_repeats"] == 0.5
    assert (
        result["questions_passed_every_repeat"] == 1
        and result["questions_passed_any_repeat"] == 2
    )


def test_report_records_hash_freeze_commit_and_baseline():
    cases = load_cases()
    rows = [
        dict(
            trial(c["id"], s == "single", c["expected_behavior"]), strategy=s, repeat=1
        )
        for c in cases
        for s in ("single", "multi")
    ]
    extra = dict(trial(cases[0]["id"], True), strategy="single", repeat=2)
    report = build_report([*rows, extra], cases, {"model": "scripted"})
    assert report["complete_repeats"] == [1]
    assert report["partial_repeat_trials_excluded_from_headline"]["count"] == 1
    assert report["systems"]["single"]["trials"] == len(cases)
    assert report["paired_question_comparison"][
        "questions_single_passed_more_repeats"
    ] == len(cases)
    assert report["questions_sha256_lf"] == FROZEN_SHA256
    assert report["questions_frozen_in_commit"] == FREEZE_COMMIT
    assert report["baseline"]["oracle_tool_baseline"]["passed"] == 20
    assert set(report["systems"]) == {"single", "multi"}


def test_quota_ids_read_structured_details_without_message():
    class FakeQuotaError(Exception):
        code = 429
        details: ClassVar[dict] = {
            "error": {
                "details": [
                    {
                        "violations": [
                            {
                                "quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"
                            }
                        ]
                    }
                ]
            }
        }

    assert quota_ids(FakeQuotaError("secret-free text")) == [
        "GenerateRequestsPerDayPerProjectPerModel-FreeTier"
    ]


# --- offline end-to-end trial with a scripted model ---------------------------------


SEEN_TEMPERATURES: list = []


class ScriptedSingle(BaseLlm):
    """Calls the metric tool once, then copies its records into the answer format."""

    model: str = "scripted-single"
    _calls: int = PrivateAttr(default=0)

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ):
        del stream
        self._calls += 1
        SEEN_TEMPERATURES.append(llm_request.config.temperature)
        if self._calls == 1:
            name = next(
                d.name
                for tool in llm_request.config.tools or []
                for d in tool.function_declarations or []
                if d.name.endswith("analyze_commerce")
            )
            part = types.Part.from_function_call(name=name, args={"metric": "orders"})
        else:
            part = types.Part.from_text(
                text=answer(
                    supported=True,
                    metric="orders",
                    group_by="none",
                    records=[{"value": 1200}],
                    reason="",
                )
            )
        yield LlmResponse(content=types.Content(role="model", parts=[part]))


def test_single_agent_trial_offline_captures_tool_responses_and_scores():
    case = next(c for c in load_cases() if c["id"] == "dev-orders")

    async def exercise():
        return await live_case(
            case["question"], "single", temperature=0.0, model=ScriptedSingle()
        )

    result = asyncio.run(exercise())
    assert result["model_responses"] == 0  # scripted responses carry no usage metadata
    assert parse_tool_response(result["tool_responses"][0]["response"])["records"] == [
        {"value": 1200}
    ]
    assert set(SEEN_TEMPERATURES) == {0.0}
    score = score_response(case, result, expected_records(case))
    assert score["passed"] and not score["unsupported_claim"]


def test_headline_uses_only_repeats_where_every_question_ran_on_both_systems():
    from scripts.run_live_evaluation import complete_repeats

    cases = [{"id": "a"}, {"id": "b"}]
    full = [
        {"id": q, "strategy": s, "repeat": 1} for q in "ab" for s in ("single", "multi")
    ]
    partial = [{"id": "a", "strategy": s, "repeat": 2} for s in ("single", "multi")]
    assert complete_repeats(full + partial, cases) == [1]


# --- offline rescoring and verification --------------------------------------------


def test_rescoring_committed_trials_reproduces_every_recorded_score():
    from scripts.run_live_evaluation import TRIALS, read_trials, rescore_trials

    trials = read_trials(TRIALS)
    rescored, mismatches = rescore_trials(trials, load_cases())
    assert len(trials) == 151 and len(rescored) == 151
    assert mismatches == []


def test_rescoring_flags_a_recorded_score_that_disagrees_with_the_scorer():
    from scripts.run_live_evaluation import TRIALS, read_trials, rescore_trials

    tampered = read_trials(TRIALS)[:1]
    tampered[0] = {**tampered[0], "passed": not tampered[0]["passed"]}
    _, mismatches = rescore_trials(tampered, load_cases())
    assert [m["field"] for m in mismatches] == ["passed"]


def test_rescoring_replays_tool_calls_to_check_grounding():
    from scripts.run_live_evaluation import rescore_trials

    invented = {
        "id": "dev-orders",
        "strategy": "single",
        "repeat": 1,
        "answer": answer(
            supported=True, metric="orders", group_by="none", records=[{"value": 7}]
        ),
        "tool_calls": [CALL],
    }
    rejected = {
        **invented,
        "tool_calls": [
            {"name": CALL["name"], "args": {"metric": "orders", "state": "x"}}
        ],
    }
    (grounded_check,), _ = rescore_trials([invented], load_cases())
    assert grounded_check["ungrounded_answer"] and not grounded_check["passed"]
    (error_check,), _ = rescore_trials([rejected], load_cases())
    assert error_check["ungrounded_value_count"] == 1  # an error response has no data


def test_rescoring_passes_provider_errors_through_unchanged():
    from scripts.run_live_evaluation import rescore_trials

    error = {"id": "dev-orders", "strategy": "multi", "repeat": 1, "passed": False}
    error["error_type"] = "ServerError"
    assert rescore_trials([error], load_cases()) == ([error], [])


def test_verify_detects_a_report_that_differs_from_the_trials(tmp_path, capsys):
    from types import SimpleNamespace

    from scripts.run_live_evaluation import META, TRIALS, rebuild, verify

    rebuilt, _ = rebuild(TRIALS, META)
    good = tmp_path / "report.json"
    good.write_text(json.dumps(rebuilt), encoding="utf-8")
    args = SimpleNamespace(trials=TRIALS, meta=META, report=good)
    assert verify(args) == 0
    rebuilt["systems"]["single"]["passed"] += 1
    good.write_text(json.dumps(rebuilt), encoding="utf-8")
    assert verify(args) == 1
    assert "/systems/single/passed" in capsys.readouterr().out


def test_run_trial_persists_tool_responses(monkeypatch):
    import scripts.evaluate_live
    from scripts.run_live_evaluation import run_trial

    case = next(c for c in load_cases() if c["id"] == "dev-orders")
    response = {"name": CALL["name"], "response": mcp_response(PAYLOAD)}

    async def fake_live_case(question, strategy, temperature=None):
        return {
            "answer": answer(
                supported=True,
                metric="orders",
                group_by="none",
                records=[{"value": 1200}],
            ),
            "tool_calls": [CALL],
            "tool_responses": [response],
            "reported_token_usage": {},
            "model_responses": 2,
            "event_count": 3,
        }

    monkeypatch.setattr(scripts.evaluate_live, "live_case", fake_live_case)
    row = asyncio.run(run_trial(case, "single", 0.0, retry_wait=0))
    assert row["tool_responses"] == [response] and row["passed"]
