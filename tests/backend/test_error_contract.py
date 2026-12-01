from __future__ import annotations

import ast
from pathlib import Path

import pytest

from syvrio.backend.api.http.channel import APIError
from syvrio.backend.api.http.errors import CONVERSATION_DEFAULT_STATUS, CONVERSATION_STATUS
from syvrio.backend.infrastructure.errors import ErrorCode, ErrorMessage
from syvrio.backend.infrastructure.persistence.errors import ConversationError

EXPECTED_STATUS = {
    ErrorCode.INVALID_REQUEST: 422,
    ErrorCode.INVALID_TITLE: 422,
    ErrorCode.INVALID_SESSION_ID: 422,
    ErrorCode.EMPTY_MESSAGE: 422,
    ErrorCode.COMMAND_REQUIRED: 422,
    ErrorCode.SESSION_UNREADABLE: 500,
    ErrorCode.SESSION_NOT_FOUND: 404,
    ErrorCode.TURN_UNAVAILABLE: 503,
    ErrorCode.EDIT_NOT_SENT: 503,
    ErrorCode.SHUTTING_DOWN: 503,
    ErrorCode.CLIENT_BUSY: 503,
}


def test_conversation_status_matches_legacy_contract():
    assert CONVERSATION_STATUS == EXPECTED_STATUS
    assert CONVERSATION_DEFAULT_STATUS == 409


@pytest.mark.parametrize(("code", "status"), EXPECTED_STATUS.items())
def test_conversation_errors_keep_code_message_and_status(code: str, status: int):
    error = APIError.from_conversation(ConversationError(code, "Readable failure."))
    assert (error.code, error.message, error.status) == (code, "Readable failure.", status)


def test_unknown_conversation_conflict_defaults_to_409():
    error = APIError.from_conversation(ConversationError("future_conflict", "Try again."))
    assert (error.code, error.message, error.status) == ("future_conflict", "Try again.", 409)


def test_error_catalog_is_unique_and_unified():
    messages = [
        value
        for name, value in vars(ErrorMessage).items()
        if name.isupper() and isinstance(value, str)
    ]
    assert messages and len(messages) == len(set(messages))
    assert all(message.strip() for message in messages)
    assert all(not any("\u4e00" <= char <= "\u9fff" for char in message) for message in messages)


def test_error_boundaries_do_not_accept_hardcoded_codes_or_messages():
    """API 边界及已收口模块不得重新引入字面量错误码或错误文案。"""
    root = Path(__file__).parents[2] / "src" / "syvrio"
    message_args = {
        "ConversationError": 1,
        "APIError": 1,
        "error_response": 1,
        "ValueError": 0,
        "RuntimeError": 0,
        "DocumentError": 0,
        "ProviderError": 2,
    }
    boundaries = {"ConversationError", "APIError", "error_response"}
    violations = []

    def is_literal(node):
        if isinstance(node, ast.BinOp):
            return is_literal(node.left) or is_literal(node.right)
        return isinstance(node, ast.JoinedStr) or (
            isinstance(node, ast.Constant) and isinstance(node.value, str)
        )

    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        uses_catalog = any(
            isinstance(node, ast.ImportFrom)
            and any(alias.name == "ErrorMessage" for alias in node.names)
            for node in ast.walk(tree)
        )
        for node in ast.walk(tree):
            if uses_catalog and isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call):
                function = node.exc.func
                kind = (
                    function.attr
                    if isinstance(function, ast.Attribute)
                    else function.id
                    if isinstance(function, ast.Name)
                    else ""
                )
                index = (
                    1
                    if kind in {"ConversationError", "APIError", "SearchArgumentError"}
                    else 2
                    if kind == "ProviderError"
                    else 0
                )
                if len(node.exc.args) > index and is_literal(node.exc.args[index]):
                    violations.append(f"{path.relative_to(root)}:{node.lineno}:raise-message")
            if not isinstance(node, ast.Call):
                continue
            function = node.func
            name = (
                function.attr
                if isinstance(function, ast.Attribute)
                else function.id
                if isinstance(function, ast.Name)
                else ""
            )
            if name not in message_args:
                continue
            if name in boundaries and node.args and is_literal(node.args[0]):
                violations.append(f"{path.relative_to(root)}:{node.lineno}:code")
            if name in boundaries or uses_catalog:
                index = message_args[name]
                if len(node.args) > index and is_literal(node.args[index]):
                    violations.append(f"{path.relative_to(root)}:{node.lineno}:message")
    assert not violations, "Use ErrorCode and ErrorMessage: " + ", ".join(violations)
