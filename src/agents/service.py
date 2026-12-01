"""Bound the cost/lifetime of one explicitly configured ADK analysis request."""

from __future__ import annotations

import asyncio
import os
import time
from threading import BoundedSemaphore
from uuid import uuid4

MAX_CONCURRENT_RUNS = 2  # Per process; deploy with one worker for this pilot.
MAX_LLM_CALLS = 8
MAX_EVENTS = 128
MAX_ANSWER_CHARS = 16000
TIMEOUT_SECONDS = 60
_slots = BoundedSemaphore(MAX_CONCURRENT_RUNS)


class AnalysisBusyError(RuntimeError):
    pass


class AnalysisOutputError(RuntimeError):
    pass


async def _run_agent(
    query: str, *, app=None, final_author="analytics_verifier", capture_trace=False
) -> dict:
    from google.adk.agents.run_config import RunConfig
    from google.adk.runners import InMemoryRunner
    from google.genai import types

    from src.agents.adk_system import build_app

    adk_app = app if app is not None else build_app()
    answers: list[str] = []
    calls: list[dict] = []
    responses: list[dict] = []
    count = 0
    model_responses = 0
    usage = {"prompt_tokens": 0, "candidate_tokens": 0, "thinking_tokens": 0}
    async with InMemoryRunner(app=adk_app) as runner:
        session = await runner.session_service.create_session(
            app_name=adk_app.name,
            user_id="local_api_user",
            session_id=f"request-{uuid4().hex}",
        )
        async for event in runner.run_async(
            user_id="local_api_user",
            session_id=session.id,
            new_message=types.Content(
                role="user", parts=[types.Part.from_text(text=query)]
            ),
            run_config=RunConfig(max_llm_calls=MAX_LLM_CALLS),
        ):
            count += 1
            if count > MAX_EVENTS:
                raise AnalysisOutputError("Agent event budget exceeded.")
            metadata = getattr(event, "usage_metadata", None)
            model_responses += metadata is not None
            for key, attribute in (
                ("prompt_tokens", "prompt_token_count"),
                ("candidate_tokens", "candidates_token_count"),
                ("thinking_tokens", "thoughts_token_count"),
            ):
                usage[key] += int(getattr(metadata, attribute, 0) or 0)
            if capture_trace and getattr(event, "content", None):
                for part in event.content.parts or []:
                    call = getattr(part, "function_call", None)
                    if call:
                        calls.append({"name": call.name, "args": dict(call.args or {})})
                    response = getattr(part, "function_response", None)
                    if response:
                        responses.append(
                            {"name": response.name, "response": response.response}
                        )
            if (
                event.author == final_author
                and event.is_final_response()
                and getattr(event, "content", None)
            ):
                answers.extend(
                    part.text
                    for part in (event.content.parts or [])
                    if getattr(part, "text", None)
                )
                if sum(map(len, answers)) > MAX_ANSWER_CHARS:
                    raise AnalysisOutputError("Answer size budget exceeded.")
    answer = "\n".join(answers).strip()
    if not answer:
        raise AnalysisOutputError("Verifier did not return a final answer.")
    result = {"answer": answer, "event_count": count, "reported_token_usage": usage}
    if capture_trace:
        result["tool_calls"] = calls
        result["tool_responses"] = responses
        # Events carrying usage metadata approximate the number of model responses.
        result["model_responses"] = model_responses
    return result


async def run_analysis(query: str) -> dict:
    if not _slots.acquire(blocking=False):
        raise AnalysisBusyError("Analysis capacity is busy; retry later.")
    started = time.perf_counter()
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):
            result = await _run_agent(query)
        return {
            "query": query,
            **result,
            "model": os.getenv("ANALYST_MODEL", ""),
            "duration_ms": round((time.perf_counter() - started) * 1000, 3),
            "execution_mode": "live_provider",
            "max_llm_calls": MAX_LLM_CALLS,
        }
    finally:
        _slots.release()
