from __future__ import annotations

from dataclasses import replace
from threading import Event

from syvrio.backend.infra.base.errors import ErrorMessage
from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.base.tokens import (
    estimate_messages_tokens,
    estimate_tokens,
    truncate_to_tokens,
)

from ....infra.config import ChatConfig, LLMConfig
from ....infra.llm.client import complete
from ....infra.llm.stream import GenerationCancelled
from ....infra.llm.structured import _extract_usage_tokens
from ....infra.persistence.llm_usage import record_llm_usage
from .prompts import SUMMARY_PROMPT

SUMMARY_REQUEST_TIMEOUT = 30.0
SUMMARY_REQUEST_RETRIES = 0


def _check_cancel(cancel: Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise GenerationCancelled(ErrorMessage.STOPPED_BY_USER)


class Summarizer:
    def summarize(
        self, previous: str, transcript: str, max_chars: int = 1200, *, cancel: Event | None = None
    ) -> str: ...


def _excerpts(text: str, limit: int) -> str:
    """在开头、中间和结尾分别采样，保持不相邻的片段分开。"""
    if len(text) <= limit:
        return text
    separator = "\n…\n"
    if limit < 20:
        return text[:limit]
    count = min(5, max(2, limit // 120))
    width = (limit - len(separator) * (count - 1)) // count
    starts = [(len(text) - width) * index // (count - 1) for index in range(count)]
    return separator.join(text[start : start + width] for start in starts)


def fallback_summary(previous: str, transcript: str, max_chars: int = 1200) -> str:
    if max_chars <= 0:
        return ""
    entire = "\n".join(part for part in (previous, transcript) if part)
    if len(entire) <= max_chars:
        return entire
    label = "本地节选：\n"
    if max_chars <= len(label):
        return entire[:max_chars]
    max_chars -= len(label)
    if not previous or not transcript:
        return label + _excerpts(previous or transcript, max_chars)
    # 为现有摘要和新增记录分别预留空间，避免旧摘要用满预算后挤掉所有新内容。
    previous_limit = max(max_chars // 3, max_chars - len(transcript) - 1)
    prior = _excerpts(previous, previous_limit)
    return label + prior + "\n" + _excerpts(transcript, max(0, max_chars - len(prior) - 1))


def _messages(previous: str, chunk: str, max_chars: int) -> list[dict]:
    return [
        {"role": "system", "content": SUMMARY_PROMPT},
        {
            "role": "user",
            "content": (
                f"已有摘要：\n{previous or '（无）'}\n\n需要压缩的对话：\n{chunk}\n\n"
                f"输出不超过 {max_chars} 字。"
            ),
        },
    ]


def _chunk_length(previous: str, source: str, start: int, max_chars: int, budget: int) -> int:
    # 字符数上限用于控制每次请求的查找成本。游标按实际 Unicode 字符推进，
    # 因此单行很长时也能继续处理后续片段。
    high = min(16000, len(source) - start)
    if (
        estimate_messages_tokens(_messages(previous, source[start : start + high], max_chars))
        <= budget
    ):
        return high
    low = 0
    while low < high:
        mid = (low + high + 1) // 2
        if (
            estimate_messages_tokens(_messages(previous, source[start : start + mid], max_chars))
            <= budget
        ):
            low = mid
        else:
            high = mid - 1
    return low


class LLMSummarizer:
    def __init__(self, config: LLMConfig):
        self.config = config

    def summarize(
        self,
        previous: str,
        transcript: str,
        max_chars: int = 1200,
        *,
        chat: ChatConfig | None = None,
        input_budget: int | None = None,
        paths: SyvrioPaths | None = None,
        cancel: Event | None = None,
    ) -> str:
        _check_cancel(cancel)
        if max_chars <= 0:
            return ""
        if self.config.requires_api_key() and not self.config.api_key():
            return fallback_summary(previous, transcript, max_chars)
        chat = chat or ChatConfig()
        budget = (
            input_budget
            if input_budget is not None
            else chat.context_window - chat.reserve_output_tokens
        )
        budget = min(budget, chat.context_window - 1)
        carry_budget = (budget - estimate_messages_tokens(_messages("", "", max_chars))) // 2
        if carry_budget <= 0:
            return fallback_summary(previous, transcript, max_chars)
        # 来自更大窗口的旧摘要本身也可能需要分段。
        if estimate_tokens(previous) > carry_budget:
            transcript = f"此前摘要：{previous}\n\n{transcript}"
            previous = ""
        offset = 0
        request_config = replace(
            self.config,
            timeout=min(float(self.config.timeout), SUMMARY_REQUEST_TIMEOUT),
            num_retries=max(0, min(int(self.config.num_retries), SUMMARY_REQUEST_RETRIES)),
        )
        # 在会话很长或窗口较小时限制前台等待时间。
        for _ in range(8):
            _check_cancel(cancel)
            if offset == len(transcript):
                return previous
            length = _chunk_length(previous, transcript, offset, max_chars, budget)
            if not length:
                break
            messages = _messages(previous, transcript[offset : offset + length], max_chars)
            output_tokens = min(
                max_chars, carry_budget, chat.context_window - estimate_messages_tokens(messages)
            )
            try:
                _check_cancel(cancel)
                response = complete(request_config, messages, max_tokens=output_tokens)
                _check_cancel(cancel)
                if paths is not None:
                    prompt_tokens, completion_tokens = _extract_usage_tokens(response)
                    record_llm_usage(
                        paths,
                        provider=self.config.provider,
                        model=self.config.model,
                        source="compaction",
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                    )
                content = (response.choices[0].message.content or "").strip()
            except GenerationCancelled:
                raise
            except Exception:
                break
            if not content:
                break
            offset += length
            previous = content[:max_chars]
            if offset == len(transcript):
                return previous
            previous = truncate_to_tokens(previous, carry_budget)
        _check_cancel(cancel)
        return fallback_summary(previous, transcript[offset:], max_chars)
