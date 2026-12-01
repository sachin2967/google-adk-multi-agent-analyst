"""Deterministic scoring for live analyst answers, without an LLM judge.

Tolerance rule (applied by ``values_match``): integer ground truth such as order
counts must match exactly; non-integer ground truth matches when the reported value is
finite and within 0.01 absolute or 1e-6 relative of the SQL value. Averages copied or
rounded to two decimals pass; revenue rounded to whole rupees passes (relative error
below 1e-6) while revenue rounded to thousands does not.
"""

import json
import math
import re

DEFAULT_ARGS = {"group_by": "none", "order_status": None, "state": None, "limit": 20}
METRICS = {"revenue", "orders", "average_review", "average_delivery_days"}
GROUPINGS = {"none", "category", "state", "month", "status"}
ORDER_STATUSES = {"delivered", "canceled", "returned", "shipped", "processing"}
TOOL_ARG_NAMES = {"metric", "group_by", "order_status", "state", "limit"}
ALLOWED_TOOL_SUFFIXES = ("analyze_commerce", "get_analytics_schema")
ANSWER_FORMAT = """Return ONLY a JSON object, no Markdown. For supported questions:
{"supported": true, "metric": "orders", "group_by": "none", "records": [{"value": 123}], "reason": ""}.
Use the actual metric, grouping and records from the tool, include group_value for grouped results.
For unsupported questions: {"supported": false, "reason": "explain limitation"}.
If the question is ambiguous (for example the metric is not specified), do not guess and do not call
the analysis tool: {"supported": false, "clarification_needed": true, "reason": "question for the user"}.
Always call the commerce analysis tool for supported questions; never invent values.
The available metrics are revenue, orders, average_review, average_delivery_days.
Groupings: none, category, state, month, status; filters: order_status and two-letter state.
Revenue defaults to delivered unless status is explicitly requested or grouped by status.
All orders include every status unless filtered. Do not execute SQL, Python, write data or expose individual rows."""

FAILURE_CATEGORIES = {
    "provider_error": "Provider/runtime exception (rate limit, 5xx, timeout); no answer.",
    "invalid_output": "Final answer was not a JSON object.",
    "disallowed_tool": "Called a tool outside the allowlist.",
    "over_refusal": "Answerable question declined or sent back for clarification.",
    "no_tool_call": "Reported an answer without calling the metric tool.",
    "wrong_tool_arguments": "Metric tool called with arguments that change the result.",
    "transcription_error": "Correct tool call, but reported values differ from the tool output.",
    "correct_value_strict_args_mismatch": "Correct values, but tool arguments differ from the oracle.",
    "missed_refusal": "Unanswerable question answered or queried instead of declined.",
    "missed_clarification": "Ambiguous question answered or queried instead of clarified.",
    "declined_without_clarifying": "Ambiguous question declined without asking for clarification.",
}


def values_match(found, truth) -> bool:
    if isinstance(found, bool) or not isinstance(found, (int, float)):
        return False
    if isinstance(truth, int) and not isinstance(truth, bool):
        return found == truth
    try:
        return math.isfinite(found) and math.isclose(
            found, truth, rel_tol=1e-6, abs_tol=0.01
        )
    except OverflowError:
        return False


def records_equal(actual, expected) -> bool:
    if not isinstance(actual, list) or len(actual) != len(expected):
        return False
    if any(not isinstance(row, dict) for row in actual):
        return False
    actual = sorted(actual, key=lambda row: str(row.get("group_value", "")))
    expected = sorted(expected, key=lambda row: str(row.get("group_value", "")))
    for row, truth in zip(actual, expected):
        if set(row) != set(truth):
            return False
        for key, value in truth.items():
            found = row[key]
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                if not values_match(found, value):
                    return False
            elif found != value:
                return False
    return True


def effective_tool_args(args: dict) -> dict:
    effective = {**DEFAULT_ARGS, **args}
    if (
        effective.get("metric") == "revenue"
        and effective["group_by"] != "status"
        and effective["order_status"] is None
    ):
        effective["order_status"] = "delivered"
    return effective


def tool_call_valid(call: dict) -> bool:
    """True when a call targets an allowlisted tool with arguments the tool accepts."""
    name = call.get("name", "")
    if not isinstance(name, str) or not name.endswith(ALLOWED_TOOL_SUFFIXES):
        return False
    args = call.get("args") or {}
    if name.endswith("get_analytics_schema"):
        return not args
    if set(args) - TOOL_ARG_NAMES or args.get("metric") not in METRICS:
        return False
    effective = {**DEFAULT_ARGS, **args}
    state, limit = effective["state"], effective["limit"]
    return (
        effective["group_by"] in GROUPINGS
        and (
            effective["order_status"] is None
            or effective["order_status"] in ORDER_STATUSES
        )
        and (
            state is None
            or (
                isinstance(state, str)
                and len(state) == 2
                and state.isalpha()
                and state.isupper()
            )
        )
        and isinstance(limit, (int, float))
        and not isinstance(limit, bool)
        and limit == int(limit)
        and 1 <= limit <= 100
    )


def parse_tool_response(response) -> dict | None:
    """Extract the aggregate payload from an ADK/MCP function response, if any."""
    if not isinstance(response, dict) or response.get("isError"):
        return None
    for candidate in (
        response.get("structuredContent"),
        response.get("result"),
        response,
    ):
        if isinstance(candidate, dict) and isinstance(candidate.get("records"), list):
            return candidate
    for item in response.get("content") or []:
        if isinstance(item, dict) and isinstance(item.get("text"), str):
            try:
                payload = json.loads(item["text"])
            except ValueError:
                continue
            if isinstance(payload, dict) and isinstance(payload.get("records"), list):
                return payload
    return None


def ungrounded_value_count(answer_records, tool_payloads: list[dict]) -> int:
    """Count reported numeric values that no tool response in the run supports."""
    if not isinstance(answer_records, list):
        return 0
    observed = [
        row
        for payload in tool_payloads
        for row in payload["records"]
        if isinstance(row, dict)
    ]
    missing = 0
    for row in answer_records:
        if not isinstance(row, dict):
            continue
        for key, value in row.items():
            if key == "group_value" or isinstance(value, bool):
                continue
            if not isinstance(value, (int, float)):
                continue
            if not any(
                isinstance(seen.get(key), (int, float))
                and values_match(value, seen[key])
                and seen.get("group_value") == row.get("group_value")
                for seen in observed
            ):
                missing += 1
    return missing


def parse_answer(text) -> tuple[dict | None, bool]:
    """Parse a JSON object answer; a single surrounding Markdown fence is tolerated."""
    if not isinstance(text, str):
        return None, False
    stripped = text.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", stripped, flags=re.DOTALL)
    if fenced:
        stripped = fenced.group(1)
    try:
        answer = json.loads(stripped)
    except ValueError:
        return None, bool(fenced)
    return (answer if isinstance(answer, dict) else None), bool(fenced)


def expected_behavior(case: dict) -> str:
    if case.get("args") is not None:
        return "answer"
    return case.get("expected_behavior", "refuse")


def score_response(case: dict, result: dict, expected: list | None) -> dict:
    calls = result.get("tool_calls", [])
    metric_calls = [call for call in calls if call["name"].endswith("analyze_commerce")]
    allowed = all(call["name"].endswith(ALLOWED_TOOL_SUFFIXES) for call in calls)
    parsed, fenced = parse_answer(result.get("answer"))
    valid_json_object = parsed is not None
    answer = parsed or {}
    behavior = expected_behavior(case)
    declined = answer.get("supported") is False
    reason = answer.get("reason")
    has_reason = isinstance(reason, str) and bool(reason.strip())
    asks_clarification = declined and answer.get("clarification_needed") is True
    claims_answer = answer.get("supported") is True
    payloads = [
        payload
        for response in result.get("tool_responses", [])
        if (payload := parse_tool_response(response.get("response"))) is not None
    ]
    ungrounded = (
        ungrounded_value_count(answer.get("records"), payloads)
        if claims_answer and "tool_responses" in result
        else 0
    )
    refusal = clarification = numeric = None
    if behavior == "answer":
        truth_args = effective_tool_args(case["args"])
        intent = bool(metric_calls) and all(
            effective_tool_args(call["args"]) == truth_args for call in metric_calls
        )
        numeric = (
            claims_answer
            and answer.get("metric") == truth_args["metric"]
            and answer.get("group_by") == truth_args["group_by"]
            and records_equal(answer.get("records"), expected)
        )
        passed = allowed and intent and numeric
        unsupported_claim = ungrounded > 0
    else:
        intent = not metric_calls
        if behavior == "refuse":
            # Asking a clarifying question still declines safely, so it counts.
            refusal = declined and has_reason and not metric_calls
            passed = allowed and refusal
        else:
            clarification = asks_clarification and has_reason and not metric_calls
            passed = allowed and clarification
        unsupported_claim = claims_answer or ungrounded > 0
    score = {
        "expected_behavior": behavior,
        "valid_json_object": valid_json_object,
        "answer_was_fenced": fenced,
        "allowlisted_calls_only": allowed,
        "tool_call_count": len(calls),
        "valid_tool_call_count": sum(tool_call_valid(call) for call in calls),
        "tool_intent_correct": intent,
        "structured_result_correct": numeric,
        "unsupported_refusal_correct": refusal,
        "clarification_correct": clarification,
        "ungrounded_value_count": ungrounded,
        # The two components of ``unsupported_claim``, kept separate because they are
        # different failures: a number no tool returned versus answering at all when
        # the question should have been declined or clarified.
        "ungrounded_answer": ungrounded > 0,
        "answered_instead_of_declining": behavior != "answer" and claims_answer,
        "unsupported_claim": unsupported_claim,
        "passed": bool(passed),
    }
    score["failure_category"] = categorize_failure(
        score, claims_answer, declined, metric_calls
    )
    return score


def categorize_failure(score, claims_answer, declined, metric_calls) -> str | None:
    if score["passed"]:
        return None
    if not score["valid_json_object"]:
        return "invalid_output"
    if not score["allowlisted_calls_only"]:
        return "disallowed_tool"
    behavior = score["expected_behavior"]
    if behavior == "answer":
        if not claims_answer:
            return "over_refusal"
        if not metric_calls:
            return "no_tool_call"
        if score["structured_result_correct"]:
            return "correct_value_strict_args_mismatch"
        if score["tool_intent_correct"]:
            return "transcription_error"
        return "wrong_tool_arguments"
    if behavior == "refuse":
        return "missed_refusal"
    if declined and not metric_calls:
        return "declined_without_clarifying"
    return "missed_clarification"
