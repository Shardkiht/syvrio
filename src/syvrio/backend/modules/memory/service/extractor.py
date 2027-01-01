from __future__ import annotations

import json
import re
from threading import Event

from pydantic import ValidationError

from syvrio.backend.infra.base.errors import SyvrioError
from syvrio.backend.modules.memory.models import (
    Candidate,
    ExtractionResult,
    MemoryContext,
    MemoryEmotion,
)

from ....infra.config import LLMConfig
from ....infra.llm.client import ChatModelError, complete, request_api_key
from ....infra.llm.stream import GenerationCancelled
from ..prompts import IMPORT_PROMPT, SYSTEM_PROMPT


class ExtractorError(SyvrioError, RuntimeError):
    pass


_STOPPED_BY_USER = "Stopped by user"


def _strip_fences(content: str) -> str:
    content = content.strip()
    if content.startswith("```"):
        content = re.sub(r"^```(?:json)?\s*", "", content)
        content = re.sub(r"\s*```$", "", content)
    return content.strip()


def _extract_json_block(content: str) -> str:
    content = _strip_fences(content)
    if content.startswith("["):
        end = content.rfind("]")
        if end == -1:
            raise ExtractorError(f"LLM 未返回完整 JSON：{content[:200]}")
        return content[: end + 1]
    start = content.find("{")
    end = content.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ExtractorError(f"LLM 未返回 JSON：{content[:200]}")
    return content[start : end + 1]


def parse_extraction(content: str) -> ExtractionResult:
    payload = json.loads(_extract_json_block(content))
    if isinstance(payload, list):
        payload = {"memories": payload}
    if not isinstance(payload, dict):
        raise ExtractorError("LLM 返回结构不是对象")
    candidates = []
    for item in payload.get("memories", []):
        if not isinstance(item, dict) or not str(item.get("text", "")).strip():
            continue
        item.setdefault("topic", "uncategorized")
        candidates.append(Candidate.model_validate(item))
    return ExtractionResult(memories=candidates)


def grounded_context(context: MemoryContext | None, *sources: str) -> MemoryContext | None:
    """保留用户描述感受的原话，包括否定词和修饰词。"""
    if context is None or context.emotion is None:
        return context
    words = context.emotion.model_dump(exclude_none=True)
    quoted = {
        phase: value for phase, value in words.items() if any(value in source for source in sources)
    }
    if quoted == words:
        return context
    emotion = MemoryEmotion.model_validate(quoted) if quoted else None
    result = context.model_copy(update={"emotion": emotion})
    return result if result.model_dump(exclude_none=True) else None


def _keep_quoted_emotions(result: ExtractionResult, source: str) -> ExtractionResult:
    for candidate in result.memories:
        candidate.context = grounded_context(candidate.context, source)
    return result


def _extraction_key(config: LLMConfig) -> str:
    try:
        return request_api_key(config)
    except ChatModelError as exc:
        raise ExtractorError(
            "未配置 LLM API Key，请运行 syvrio setup 将密钥保存到系统凭据。"
        ) from exc


def _check_cancel(cancel: Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise GenerationCancelled(_STOPPED_BY_USER)


def _extract_response(completer, config, messages, api_key, cancel: Event | None = None):
    options = {"api_key": api_key}
    _check_cancel(cancel)
    try:
        response = completer(config, messages, response_format={"type": "json_object"}, **options)
        _check_cancel(cancel)
        return response
    except GenerationCancelled:
        raise
    except Exception as exc:
        # 仅对明确拒绝 JSON 输出格式的请求重试，鉴权、超时等故障直接上报。
        message = str(exc).lower()
        format_error = any(
            token in message for token in ("response_format", "json_object", "json mode")
        )
        rejected = any(
            token in message
            for token in (
                "unsupported",
                "not support",
                "doesn't support",
                "invalid",
                "unknown",
                "unrecognized",
                "not permitted",
                "not allowed",
            )
        )
        if getattr(exc, "status_code", None) not in {None, 400, 422} or not (
            format_error and rejected
        ):
            raise ExtractorError(f"LLM 调用失败：{exc}") from exc
    _check_cancel(cancel)
    response = completer(config, messages, **options)
    _check_cancel(cancel)
    return response


class LLMExtractor:
    def __init__(self, config: LLMConfig):
        self.config = config

    def extract(
        self, text: str, context: str = "", *, cancel: Event | None = None
    ) -> ExtractionResult:
        _check_cancel(cancel)
        api_key = _extraction_key(self.config)
        user_content = f"既有记忆：\n{context or '（暂无）'}\n\n对话内容：\n{text}"
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ]
        response = _extract_response(complete, self.config, messages, api_key, cancel)
        _check_cancel(cancel)
        content = response.choices[0].message.content or ""
        return _keep_quoted_emotions(parse_extraction(content), text)


class StaticExtractor:
    """测试与离线演示用的固定抽取器。"""

    def __init__(self, result: ExtractionResult):
        self.result = result

    def extract(
        self, text: str, context: str = "", *, cancel: Event | None = None
    ) -> ExtractionResult:
        _check_cancel(cancel)
        return self.result


def parse_import(content: str) -> ExtractionResult:
    """严格校验导入输出：任一条目不合法即抛错，由上层回传 AI 重出。"""
    payload = json.loads(_extract_json_block(content))
    if isinstance(payload, list):
        payload = {"memories": payload}
    items = payload.get("memories") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        raise ExtractorError("顶层缺少 memories 数组")
    candidates = []
    for index, item in enumerate(items):
        if not isinstance(item, dict) or not str(item.get("text", "")).strip():
            raise ExtractorError(f"第 {index + 1} 条缺少 text")
        item.setdefault("topic", "uncategorized")
        try:
            candidates.append(Candidate.model_validate(item))
        except ValidationError as exc:
            reason = exc.errors()[0]["msg"]
            raise ExtractorError(f"第 {index + 1} 条字段不合法：{reason}") from exc
    return ExtractionResult(memories=candidates)


class ImportExtractor:
    """导入抽取：输出必须通过严格校验，失败带着错误回传重出，连续失败整块放弃。"""

    def __init__(
        self,
        config: LLMConfig,
        completer=complete,
        max_attempts: int = 3,
        topics: list[str] | None = None,
    ):
        self.config = config
        self.completer = completer
        self.max_attempts = max_attempts
        # vault 已有主题：新条目优先归入既有主题，避免增量导入产生碎片主题。
        self.topics = [topic for topic in (topics or []) if topic]

    def extract(
        self, text: str, context: str = "", *, cancel: Event | None = None
    ) -> ExtractionResult:
        _check_cancel(cancel)
        api_key = _extraction_key(self.config)
        topic_hint = (
            "\n\nvault 已有主题（新条目优先归入这里的既有主题，对照标题与说明归类，确属新领域才新建）：\n"
            + "\n".join(f"- {topic}" for topic in self.topics)
            if self.topics
            else ""
        )
        user_content = (
            f"现有事实与待审项（仅作参照）：\n{context}\n\n待整理内容：\n{text}{topic_hint}"
        )
        feedback = ""
        for _ in range(self.max_attempts):
            _check_cancel(cancel)
            content = (
                user_content
                if not feedback
                else f"{user_content}\n\n上一轮输出被拒绝：{feedback}\n请修正后重新输出完整 JSON。"
            )
            messages = [
                {"role": "system", "content": IMPORT_PROMPT},
                {"role": "user", "content": content},
            ]
            response = _extract_response(self.completer, self.config, messages, api_key, cancel)
            _check_cancel(cancel)
            try:
                result = parse_import(response.choices[0].message.content or "")
                return _keep_quoted_emotions(result, text)
            except (ExtractorError, json.JSONDecodeError) as exc:
                feedback = str(exc)[:300]
        raise ExtractorError(f"导入抽取连续 {self.max_attempts} 次未通过格式校验：{feedback}")


def split_chunks(text: str, max_chars: int = 6000) -> list[str]:
    """按空行段落切块；只控制大小，语义整理交给导入抽取器。"""
    chunks: list[str] = []
    current = ""
    for paragraph in text.split("\n\n"):
        while len(paragraph) > max_chars:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(paragraph[:max_chars])
            paragraph = paragraph[max_chars:]
        if not paragraph.strip():
            continue
        if current and len(current) + len(paragraph) + 2 > max_chars:
            chunks.append(current)
            current = paragraph
        else:
            current = f"{current}\n\n{paragraph}" if current else paragraph
    if current.strip():
        chunks.append(current)
    return chunks
