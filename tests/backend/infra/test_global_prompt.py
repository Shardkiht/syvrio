"""共享提示词条款：组装行为，以及"每个提示词都声明过条款"的守卫。

新增提示词若忘记组装共享条款，这里的参数化用例会失败，避免约束悄悄漏掉。
"""

from __future__ import annotations

import pytest

from syvrio.backend.infra.llm.global_prompt import CLAUSES, HEADER, compose
from syvrio.backend.modules.chat.service import prompts as chat_prompts
from syvrio.backend.modules.memory import prompts as memory_prompts

FRAGMENT_PROMPTS = frozenset({"CONTEXT_PROMPT", "BACKGROUND_SEARCH_PROMPT"})


def _discovered_prompts() -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for label, module in (("memory", memory_prompts), ("chat", chat_prompts)):
        for name, value in sorted(vars(module).items()):
            if (
                name.endswith("_PROMPT")
                and not name.startswith("_")
                and isinstance(value, str)
                and name not in FRAGMENT_PROMPTS
            ):
                found.append((f"{label}.{name}", value))
    return found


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


def test_language_clause_allows_explicit_other_language_request():
    assert "除非用户明确要求使用其他语言" in CLAUSES["language"]


@pytest.mark.parametrize("prompt_id,content", _discovered_prompts())
def test_every_prompt_declares_shared_clauses(prompt_id, content):
    assert HEADER in content, f"{prompt_id} 未组装共享条款"


@pytest.mark.parametrize(
    "prompt",
    [
        chat_prompts.SUMMARY_PROMPT,
        memory_prompts.TITLE_PROMPT,
        memory_prompts.CONTEXT_FILL_PROMPT,
    ],
)
def test_prompts_producing_persisted_text_include_no_secrets_clause(prompt):
    assert CLAUSES["no_secrets"] in prompt
