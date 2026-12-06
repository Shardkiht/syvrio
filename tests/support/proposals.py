"""模拟模型在审阅完 review_required 证据后再次发起同一写入工具调用。"""

import json

from syvrio.backend.infra.llm.models import AssistantTurn, ToolCall


def decision_turn(call_id, *, before=(), after=(), content=""):
    def respond(messages):
        assistant = next(
            row
            for row in reversed(messages)
            if row["role"] == "assistant" and row.get("tool_calls")
        )
        prior = assistant["tool_calls"][-1]["function"]
        raw = prior.get("arguments", "{}")
        args = json.loads(raw) if isinstance(raw, str) else dict(raw)
        call = ToolCall(call_id, prior["name"], args)
        return AssistantTurn(content=content, tool_calls=[*before, call, *after])

    return respond
