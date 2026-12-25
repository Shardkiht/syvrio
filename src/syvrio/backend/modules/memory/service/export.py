"""Documents（画像与正式记忆）的可读 Markdown 导出格式化。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from syvrio.backend.infra.base.time import utc_timestamp


def _format_context_note(context: object) -> str:
    if context is None:
        return ""
    data = context.model_dump(exclude_none=True) if hasattr(context, "model_dump") else context
    if not isinstance(data, dict) or not data:
        return ""
    parts: list[str] = []
    if event_time := data.get("event_time"):
        parts.append(f"event: {event_time}")
    valid_from = data.get("valid_from")
    valid_to = data.get("valid_to")
    if valid_from and valid_to:
        parts.append(f"valid: {valid_from} to {valid_to}")
    elif valid_from:
        parts.append(f"valid from: {valid_from}")
    elif valid_to:
        parts.append(f"valid until: {valid_to}")
    if location := data.get("location"):
        parts.append(f"location: {location}")
    emotion = data.get("emotion")
    if isinstance(emotion, dict) and emotion:
        emotion_values = [str(value).strip() for value in emotion.values() if str(value).strip()]
        if emotion_values:
            parts.append(f"emotion: {', '.join(emotion_values)}")
    elif isinstance(emotion, str) and emotion.strip():
        parts.append(f"emotion: {emotion.strip()}")
    return "; ".join(parts)


def format_documents_markdown(
    *,
    scope: Literal["all", "memories", "profile"],
    profile_text: str | None,
    profile_generated_at: str,
    topics: Sequence[dict],
    entries_by_topic: dict[str, Sequence],
    selected_topic: str = "",
    exported_at: str | None = None,
) -> str:
    """将画像与正式记忆按范围和主题格式化为可读 Markdown。"""
    if scope == "profile":
        heading = "Syvrio Profile"
    elif selected_topic:
        matched = next((t for t in topics if t.get("topic") == selected_topic), None)
        heading = (str(matched.get("title") or "").strip() if matched else "") or selected_topic
    else:
        heading = "Syvrio Documents"

    export_stamp = exported_at or utc_timestamp()
    sections: list[str] = [f"# {heading}", f"- Exported: {export_stamp}"]

    if scope in ("all", "profile"):
        clean_profile = (profile_text or "").strip()
        if clean_profile:
            block = ["## Profile"]
            if profile_generated_at:
                block.append(f"*Generated: {profile_generated_at}*")
            block.append(clean_profile)
            sections.append("\n\n".join(block))
        else:
            sections.append("## Profile\n\nNot generated yet.")

    if scope in ("all", "memories"):
        memory_blocks: list[str] = []
        topic_list = [t for t in topics if not selected_topic or t.get("topic") == selected_topic]
        if selected_topic and not topic_list:
            topic_list = [{"topic": selected_topic, "title": selected_topic, "description": ""}]

        for topic_info in topic_list:
            topic_key = str(topic_info.get("topic") or "")
            entries = list(entries_by_topic.get(topic_key, ()))
            if not entries and not selected_topic:
                continue
            topic_title = str(topic_info.get("title") or "").strip() or topic_key
            description = str(topic_info.get("description") or "").strip()
            lines: list[str] = [f"### {topic_title}"]
            if description:
                lines.append("")
                lines.append(description)
            if entries:
                lines.append("")
                for entry in entries:
                    text = str(getattr(entry, "text", "") or "").strip()
                    note = _format_context_note(getattr(entry, "context", None))
                    if note:
                        lines.append(f"- {text} *({note})*")
                    else:
                        lines.append(f"- {text}")
            else:
                lines.append("")
                lines.append("No memories yet.")
            memory_blocks.append("\n".join(lines))

        if memory_blocks:
            sections.append("## Memories\n\n" + "\n\n".join(memory_blocks))
        else:
            sections.append("## Memories\n\nNo memories recorded yet.")

    return "\n\n".join(sections) + "\n"
