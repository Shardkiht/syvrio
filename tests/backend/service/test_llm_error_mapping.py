"""M17 错误映射：异常类别转固定错误码与固定文案，原文只进诊断事件。"""

from __future__ import annotations

import pytest

from syvrio.backend.infra.llm import ChatModelError, GenerationCancelled
from syvrio.backend.infra.llm.stream import (
    LLM_ERROR_MESSAGES,
    classify_llm_error,
    http_status_code,
)
from syvrio.backend.modules.memory.background.model import failure_message

pytestmark = pytest.mark.agent


def test_classify_llm_error_maps_categories_without_raw_provider_text():
    class RateLimitError(Exception):
        pass

    cases = [
        (TimeoutError("raw sk-secret timeout"), "llm_timeout"),
        (RateLimitError("raw sk-secret 429"), "llm_rate_limit"),
        (RuntimeError("401 invalid api key sk-secret"), "llm_auth"),
        (RuntimeError("maximum context length exceeded sk-secret"), "llm_context_length"),
        (ConnectionError("raw sk-secret unreachable"), "llm_connection"),
        (RuntimeError("400 invalid model sk-secret"), "llm_bad_request"),
        (ValueError("synthetic random failure sk-secret"), "llm_failed"),
    ]
    for error, expected in cases:
        code, message = classify_llm_error(error)
        assert code == expected
        assert message == LLM_ERROR_MESSAGES[expected]
        assert "sk-secret" not in message


def test_classify_llm_error_ignores_bare_numbers_in_provider_text():
    """token 数、端口、请求 ID 里的裸数字不得把普通失败误判成限流/鉴权/参数错误。"""
    cases = [
        ("upstream error: prompt_tokens=4290, request_id=abc", "llm_failed"),
        ("connect error to host:4040 refused", "llm_failed"),
        ("job 4001 failed unexpectedly", "llm_failed"),
        ("trace 4012: unknown state", "llm_failed"),
        ("model returned 4032 tokens", "llm_failed"),
    ]
    for raw, expected in cases:
        assert classify_llm_error(RuntimeError(raw))[0] == expected
        assert "rate limited" not in failure_message(RuntimeError(raw), "Dream")
        assert "authenticate" not in failure_message(RuntimeError(raw), "Dream")


def test_classify_llm_error_uses_structured_status_code():
    class ProviderError(Exception):
        def __init__(self, status_code: int):
            super().__init__(f"provider returned {status_code}")
            self.status_code = status_code

    assert classify_llm_error(ProviderError(429))[0] == "llm_rate_limit"
    assert classify_llm_error(ProviderError(401))[0] == "llm_auth"
    assert classify_llm_error(ProviderError(403))[0] == "llm_auth"
    assert classify_llm_error(ProviderError(404))[0] == "llm_bad_request"
    assert classify_llm_error(ProviderError(400))[0] == "llm_bad_request"
    assert classify_llm_error(ProviderError(500))[0] == "llm_failed"


def test_http_status_code_reads_attribute_and_response_only():
    class WithAttr(Exception):
        status_code = 429

    class WithResponse(Exception):
        def __init__(self):
            super().__init__("boom")
            self.response = type("R", (), {"status_code": 401})()

    class WithString(Exception):
        status_code = "503"

    assert http_status_code(WithAttr()) == 429
    assert http_status_code(WithResponse()) == 401
    assert http_status_code(WithString()) == 503
    assert http_status_code(RuntimeError("status 429 in text")) is None


def test_failure_message_keeps_stage_and_drops_raw_text():
    raw = "RAW-SECRET provider payload"
    assert failure_message(TimeoutError(raw), "Dream") == (
        "Dream timed out waiting for the model. Check the provider connection and retry."
    )
    assert raw not in failure_message(ValueError(raw), "Maintenance")
    assert "Maintenance" in failure_message(ValueError(raw), "Maintenance")


def test_chat_model_error_carries_code_and_generation_cancel_is_distinct():
    assert ChatModelError("boom").code == "llm_failed"
    assert ChatModelError("fixed", code="llm_context_length").code == "llm_context_length"
    assert GenerationCancelled("Stopped by user").code == "llm_cancelled"
