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


def test_classify_preserves_specific_chat_model_codes_and_avoids_local_oserror_misclassification():
    for code in (
        "llm_missing_key",
        "llm_output_limit",
        "llm_unsupported_input",
        "llm_context_length",
    ):
        err = ChatModelError("custom detail", code=code)
        assert classify_llm_error(err) == (code, LLM_ERROR_MESSAGES[code])

    # PermissionError / FileNotFoundError 等本地 OSError 不能被误判成 llm_auth / llm_bad_request。
    assert classify_llm_error(PermissionError("permission denied"))[0] == "llm_failed"
    assert classify_llm_error(FileNotFoundError("file does not exist"))[0] == "llm_failed"

    assert "API key" in failure_message(
        ChatModelError("missing", code="llm_missing_key"), "Maintenance"
    )
    assert "output limit" in failure_message(
        ChatModelError("limit", code="llm_output_limit"), "Dream"
    )
    assert "cannot handle the input" in failure_message(
        ChatModelError("vision", code="llm_unsupported_input"), "Distillation"
    )


def test_classify_llm_error_keeps_dns_and_tls_oserror_out_of_generic_short_circuit():
    import socket
    import ssl

    assert classify_llm_error(socket.gaierror(-2, "Name or service not known"))[0] == (
        "llm_connection"
    )
    assert classify_llm_error(ssl.SSLError("The handshake operation timed out"))[0] == "llm_timeout"
    assert classify_llm_error(ssl.SSLError("EOF occurred in violation of protocol"))[0] == (
        "llm_connection"
    )


@pytest.mark.parametrize("reason", ["length", "content_filter"])
def test_stream_tool_truncation_raises_llm_output_limit(reason):
    from syvrio.backend.infra.llm.stream import _StreamAccumulator

    acc = _StreamAccumulator(None, None)
    acc.feed(
        {
            "choices": [
                {
                    "finish_reason": reason,
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call-1",
                                "function": {"name": "recall", "arguments": '{"query":'},
                            }
                        ]
                    },
                }
            ]
        }
    )
    with pytest.raises(ChatModelError) as exc:
        acc.finish()
    assert exc.value.code == "llm_output_limit"


def test_context_budget_and_empty_reply_raise_specific_codes(tmp_path):
    from syvrio.backend.infra.config import ChatConfig, Config, LLMConfig, RetrievalConfig
    from syvrio.backend.infra.llm.models import AssistantTurn
    from syvrio.backend.modules.chat.service.context import ContextManager
    from syvrio.backend.modules.chat.service.runtime import AgentRuntime
    from syvrio.backend.modules.memory import MemoryService
    from syvrio.backend.modules.sessions.repo.store import SessionStore

    ctx = ContextManager(ChatConfig(context_window=2048), summarizer=None, sessions=None)  # type: ignore[arg-type]
    with pytest.raises(ChatModelError) as budget_err:
        ctx.check_input_budget(used=ctx.input_budget + 10, tool_tokens=100)
    assert budget_err.value.code == "llm_context_length"

    class EmptyModel:
        def chat(self, messages, tools, on_delta=None):
            return AssistantTurn(content="   ")

    config = Config(
        vault=tmp_path / "vault",
        llm=LLMConfig(),
        chat=ChatConfig(context_window=32000, auto_recall=0, recall_rewrite=False),
        retrieval=RetrievalConfig(method="keyword"),
    )
    service = MemoryService(config)
    service.initialize_files()
    runtime = AgentRuntime(service, EmptyModel(), SessionStore(config.vault), config=config.chat)
    runtime.start()
    with pytest.raises(ChatModelError) as empty_err:
        runtime.ask("hello")
    assert empty_err.value.code == "llm_empty_response"
