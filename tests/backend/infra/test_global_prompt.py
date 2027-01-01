"""共享提示词条款：组装行为，以及"每个提示词都声明过条款"的守卫。

新增提示词若忘记组装共享条款，这里的参数化用例会失败，避免约束悄悄漏掉。
"""

from __future__ import annotations

import pytest

from syvrio.backend.infra.llm.global_prompt import CLAUSES, HEADER, compose
from syvrio.backend.modules.chat.service import prompts as chat_prompts
from syvrio.backend.modules.memory import prompts as memory_prompts

MEMORY_PROMPTS = (
    "SYSTEM_PROMPT",
    "IMPORT_PROMPT",
    "DISTILL_PROMPT",
    "DISTILL_REVIEW_PROMPT",
    "CONTEXT_FILL_PROMPT",
    "MAINTENANCE_PROMPT",
    "DREAM_PROFILE_PROMPT",
    "DREAM_INFER_PROMPT",
    "TITLE_PROMPT",
)
CHAT_PROMPTS = ("MECHANISM_PROMPT", "REWRITE_PROMPT", "SUMMARY_PROMPT")


def test_compose_appends_selected_clauses_in_fixed_order():
    composed = compose("任务说明", "no_secrets", "language")
    assert composed.startswith("任务说明")
    assert HEADER in composed
    # 顺序跟随条款库定义，不跟随调用顺序。
    assert composed.index(CLAUSES["language"]) < composed.index(CLAUSES["no_secrets"])
    assert CLAUSES["output_format"] not in composed


def test_compose_is_idempotent_and_rejects_unknown_clause():
    once = compose("任务说明", "language", "no_secrets")
    assert compose(once, "language", "no_secrets") == once
    with pytest.raises(KeyError):
        compose("任务说明", "unknown_clause")


@pytest.mark.parametrize("name", [*MEMORY_PROMPTS, *CHAT_PROMPTS])
def test_every_prompt_declares_shared_clauses(name):
    module = memory_prompts if name in MEMORY_PROMPTS else chat_prompts
    assert HEADER in getattr(module, name), f"{name} 未组装共享条款"
