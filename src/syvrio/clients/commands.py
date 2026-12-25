"""纯客户端 CLI 业务子命令：只通过 ResidentClient 走本地协议，不触达后端内部或离线运维。"""

from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import typer

from syvrio.backend.entries.local.client import ResidentClient
from syvrio.backend.entries.local.contracts import (
    SESSION_ID_RE,
    SUPPORTED_SUFFIXES,
    ErrorMessage,
    MemoryContext,
    MemoryCorrection,
    MemoryDraft,
)

from .session_ui import print_sessions
from .tui.launcher import run_chat
from .ui import console, fail, print_hits, styled_table


class DreamAction(StrEnum):
    run = "run"
    status = "status"


class ExportScope(StrEnum):
    all = "all"
    memories = "memories"
    profile = "profile"


def register_client_commands(
    app: typer.Typer,
    *,
    config_option: Any,
    get_service: Callable[[Path | None], ResidentClient],
) -> None:
    """将纯客户端业务子命令注册到主 Typer 应用。"""

    @app.command()
    def chat(
        resume: str | None = typer.Option(None, "--resume", "-r", help="恢复指定会话 ID"),
        config: Path | None = config_option,
    ) -> None:
        """启动交互式记忆 Agent。支持 /new /sessions /compact 等命令。"""
        run_chat(get_service(config), resume)

    @app.command("sessions")
    def list_sessions(
        limit: int = typer.Option(20, "--limit", "-n"),
        archived: bool = typer.Option(False, "--archived", help="列出已归档的会话"),
        archive: str | None = typer.Option(None, "--archive", metavar="ID", help="将会话移入归档"),
        restore: str | None = typer.Option(
            None, "--restore", metavar="ID", help="还原已归档的会话"
        ),
        purge: str | None = typer.Option(
            None, "--delete-permanently", metavar="ID", help="确认后永久删除已归档的会话"
        ),
        config: Path | None = config_option,
    ) -> None:
        """列出、归档或还原会话。"""
        if sum(value is not None for value in (archive, restore, purge)) + archived > 1:
            raise typer.BadParameter(ErrorMessage.SELECT_ONLY_ONE_SESSION_ACTION)
        target = next((value for value in (archive, restore, purge) if value is not None), None)
        if target is not None and not SESSION_ID_RE.fullmatch(target):
            raise typer.BadParameter(ErrorMessage.INVALID_SESSION_ID)
        service = get_service(config)
        if target is None:
            print_sessions(
                service.call("sessions", limit=limit, archived=True)
                if archived
                else service.call("sessions", limit=limit)
            )
            return
        path = f"/api/sessions/{target}"
        try:
            if purge is not None:
                preview = service.request("GET", path + "/deletion-preview")
                for item in preview["pending"]:
                    typer.echo(f"将同时移除候选 {item['id']}  {item['text']}")
                if not typer.confirm(f"永久删除已归档的会话 {target} 及其附件？", default=False):
                    return
                service.request(
                    "DELETE",
                    path,
                    params={
                        "permanent": True,
                        "confirmed": True,
                        "pending_revision": preview["revision"],
                    },
                )
                typer.echo(f"已永久删除 {target}")
            else:
                operation = "archive" if archive is not None else "restore"
                service.request("POST", f"{path}/{operation}")
                typer.echo(f"{'已归档' if archive is not None else '已还原'} {target}")
        except (KeyError, ValueError) as exc:
            fail(str(exc), exc=exc)

    @app.command("note")
    @app.command()
    def memorize(
        text: str = typer.Argument(..., help="已确认的事实原文"),
        topic: str = typer.Option("uncategorized", "--topic", "-t", help="记忆主题"),
        config: Path | None = config_option,
    ) -> None:
        """保存一条明确事实。"""
        try:
            entry = get_service(config).memorize(MemoryDraft(text=text, topic=topic))
            console.print(f"已记录 [{entry.topic}] {entry.text}", markup=False)
        except ValueError as exc:
            fail(str(exc), exc=exc)

    @app.command("import")
    def import_memories(
        path: Annotated[
            Path, typer.Argument(help="要导入的文本、聊天导出或文档文件/目录", exists=True)
        ],
        apply: bool = typer.Option(False, "--apply", help="实际写入；默认只打印计划"),
        config: Path | None = config_option,
    ) -> None:
        """导入文本或文档：AI 整理成条目，程序裁决写入；默认 dry-run（仍调用模型）。"""
        try:
            files = (
                sorted(
                    file
                    for file in path.iterdir()
                    if file.is_file() and file.suffix.lower() in SUPPORTED_SUFFIXES
                )
                if path.is_dir()
                else [path]
            )
            result = get_service(config).import_files(files, apply)
        except (OSError, ValueError) as exc:
            fail(str(exc), exc=exc)
        for file, chunks in result["file_chunks"]:
            console.print(f"{file}：{chunks} 块", markup=False)
        for message in result["errors"]:
            console.print(message, markup=False)
        if not result["chunks"]:
            fail("所有块抽取失败，未写入任何内容。")
        mode = "已写入" if apply else "计划写入（dry-run，确认无误后加 --apply 落盘）"
        console.print(
            f"[bold]{mode}[/]：直写 {result['saved']} · 待确认 {result['queued']} · "
            f"重复 {result['duplicates']} · 拦截 {result['blocked']}"
        )
        if apply and result["queued"]:
            console.print("运行 syvrio pending 查看待确认条目。")
        if result["errors"]:
            console.print(
                f"部分导入失败：{result['failed_files']} 个文件、{result['failed_chunks']} 个文本块；已处理部分不会回滚。"
            )
            raise typer.Exit(code=1)

    @app.command()
    def recall(
        query: str = typer.Argument(..., help="检索关键词"),
        limit: int | None = typer.Option(None, "--limit", "-n", min=1, help="最多返回条数"),
        date_from: str | None = typer.Option(None, "--from", help="事件起始日期：年、年月或年月日"),
        date_to: str | None = typer.Option(None, "--to", help="事件截止日期"),
        location: str | None = typer.Option(None, "--location", help="明确记载的地点"),
        emotion: str | None = typer.Option(None, "--emotion", help="明确表达的情绪"),
        config: Path | None = config_option,
    ) -> None:
        """检索记忆。"""
        try:
            hits = get_service(config).recall(
                query,
                limit,
                time_range={"start": date_from, "end": date_to} if date_from or date_to else None,
                location=location,
                emotion=emotion,
            )
        except ValueError as exc:
            fail(str(exc), exc=exc)
            return
        print_hits(query, hits)

    @app.command("evolve", hidden=True)
    @app.command()
    def transition(
        entry_id: str = typer.Argument(...),
        text: str = typer.Argument(..., help="变化后的事实"),
        topic: str = typer.Option(..., "--topic", "-t", help="新状态的主题"),
        effective_from: str | None = typer.Option(None, "--from", help="新状态的起始日期"),
        previous_valid_to: str | None = typer.Option(
            None, "--previous-until", help="旧状态的截止日期"
        ),
        config: Path | None = config_option,
    ) -> None:
        """记录已发生的状态变化，保留历史；原先记错请使用 correct。"""
        try:
            context = MemoryContext(valid_from=effective_from) if effective_from else None
            draft = MemoryDraft(text=text, topic=topic, context=context)
            entry = get_service(config).transition(entry_id, draft, previous_valid_to)
            console.print(f"已记录时间变化：{entry.id}")
        except (ValueError, KeyError) as exc:
            fail(str(exc), exc=exc)

    @app.command("profile")
    def profile(
        config: Path | None = config_option,
    ) -> None:
        """查看最近一次 Dream 生成的画像。"""
        console.print(
            get_service(config).call("profile") or "暂无画像，可运行 syvrio dream。", markup=False
        )

    @app.command("dream")
    def dream(
        action: Annotated[DreamAction, typer.Argument()] = DreamAction.run,
        config: Path | None = config_option,
    ) -> None:
        """更新画像并生成待审推断，或查看 Dream 状态。"""
        result = get_service(config).call("dream", action=action.value)
        if result["status"] != "ok":
            fail(result["message"])
        console.print(result["message"], markup=False)

    @app.command("maintenance")
    def memory_maintenance(
        action: Annotated[str, typer.Argument(help="run / status")] = "status",
        config: Path | None = config_option,
    ) -> None:
        """排队检查正式记忆，或查看进度；在 Web Pending 中审核建议。"""
        if action not in ("run", "status"):
            raise typer.BadParameter(ErrorMessage.USE_RUN_OR_STATUS)
        client = get_service(config)
        job = (
            client.request("POST", "/api/maintenance/run")
            if action == "run"
            else client.request("GET", "/api/maintenance/status")
        )
        console.print(job)

    @app.command("inferences")
    def inferences(
        inference_id: str | None = typer.Argument(None),
        action: str | None = typer.Option(None, "--action", help="confirm / reject / correct"),
        text: str | None = typer.Option(None, "--text", help="更正后的假设内容"),
        config: Path | None = config_option,
    ) -> None:
        """查看或审查推断；确认不会自动写入事实记忆。"""
        service = get_service(config)
        try:
            if action:
                if not inference_id:
                    raise ValueError(ErrorMessage.AN_INFERENCE_ID_IS_REQUIRED_FOR_THIS_ACTION)
                items = [service.review_inference(inference_id, action, text)]
            else:
                items = [
                    item
                    for item in service.list_inferences()
                    if not inference_id or item.id == inference_id
                ]
            for item in items:
                console.print(item.model_dump_json(), markup=False)
        except (KeyError, ValueError) as exc:
            fail(str(exc), exc=exc)

    @app.command()
    def pending(
        config: Path | None = config_option,
    ) -> None:
        """列出待确认候选。"""
        items = get_service(config).pending()
        if not items:
            console.print("[dim]没有待确认项。[/dim]")
            return
        table = styled_table("待确认")
        table.add_column("ID")
        table.add_column("主题")
        table.add_column("待确认问题")
        table.add_column("关联记忆")
        table.add_column("内容", overflow="fold")
        for item in items:
            table.add_row(
                item.id, item.topic, item.question, ", ".join(item.related_ids), item.text
            )
        console.print(table)

    @app.command()
    def approve(
        item_id: str = typer.Argument(..., help="待确认项 ID"),
        config: Path | None = config_option,
    ) -> None:
        """确认一条候选并写入记忆库。"""
        try:
            entry = get_service(config).approve(item_id)
        except KeyError as exc:
            fail(str(exc), exc=exc)
            return
        except ValueError as exc:
            fail(str(exc), exc=exc)
            return
        console.print(f"[bold]已写入[/] [{entry.topic}] {entry.text}")

    @app.command()
    def reject(
        item_id: str = typer.Argument(..., help="待确认项 ID"),
        config: Path | None = config_option,
    ) -> None:
        """拒绝一条待确认候选，保留处理记录。"""
        try:
            item = get_service(config).reject(item_id)
        except KeyError as exc:
            fail(str(exc), exc=exc)
            return
        console.print(f"[dim]已拒绝[/dim] {item.id} {item.text}")

    @app.command()
    def correct(
        entry_id: str = typer.Argument(..., help="要更正的记忆 ID"),
        text: str = typer.Argument(..., help="更正后的完整表述"),
        topic: str | None = typer.Option(None, "--topic", "-t", help="更正后的主题"),
        expected_revision: int | None = typer.Option(None, "--expected-revision", min=1),
        config: Path | None = config_option,
    ) -> None:
        """更正同一条正式记忆，并保存版本历史。"""
        try:
            patch = MemoryCorrection(text=text, expected_revision=expected_revision)
            if topic is not None:
                patch.topic = topic
            entry = get_service(config).correct(entry_id, patch)
        except KeyError as exc:
            fail(str(exc), exc=exc)
            return
        except ValueError as exc:
            fail(str(exc), exc=exc)
            return
        console.print(f"[bold]已更正[/] [{entry.topic}] {entry.text}")
        console.print(f"[dim]记忆 {entry_id} · 修订号 {entry.revision}[/dim]")

    @app.command("forget", hidden=True)
    @app.command()
    def deprecate(
        entry_id: str = typer.Argument(..., help="要弃用的记忆 ID"),
        config: Path | None = config_option,
    ) -> None:
        """弃用一条记忆，保留 ID、原文、来源和审计记录。"""
        try:
            entry = get_service(config).deprecate(entry_id)
        except KeyError as exc:
            fail(str(exc), exc=exc)
            return
        except ValueError as exc:
            fail(str(exc), exc=exc)
            return
        console.print(f"[bold]已弃用[/] {entry.id} [{entry.topic}] {entry.text}")

    @app.command("topics")
    def list_topics(
        config: Path | None = config_option,
    ) -> None:
        """列出记忆主题。"""
        topics = get_service(config).topics()
        if not topics:
            console.print("[dim]记忆库为空。[/dim]")
            return
        table = styled_table("记忆主题")
        table.add_column("主题")
        table.add_column("标题")
        table.add_column("条目")
        table.add_column("更新")
        for topic in topics:
            table.add_row(topic["topic"], topic["title"], str(topic["entries"]), topic["updated"])
        console.print(table)

    @app.command()
    def status(
        config: Path | None = config_option,
    ) -> None:
        """查看记忆库状态。"""
        info = get_service(config).status()
        console.print(f"记忆库：{info['vault']}")
        console.print(f"主题 {info['topics']} · 条目 {info['entries']} · 待确认 {info['pending']}")
        console.print(f"检索 {info['retrieval']}")

    export_app = typer.Typer(help="导出会话或记忆文档为可读 Markdown。")

    @export_app.command("session")
    def export_session(
        session_id: str = typer.Argument(..., help="要导出的会话 ID"),
        archived: bool = typer.Option(False, "--archived", help="从归档会话中导出"),
        output: Annotated[
            Path | None,
            typer.Option("--output", "-o", help="写入目标 Markdown 文件；省略时输出到标准输出"),
        ] = None,
        config: Path | None = config_option,
    ) -> None:
        """将单条会话导出为可读 Markdown。"""
        if not SESSION_ID_RE.fullmatch(session_id):
            raise typer.BadParameter(ErrorMessage.INVALID_SESSION_ID)
        try:
            markdown = get_service(config).request_text(
                "GET",
                f"/api/sessions/{session_id}/export.md",
                params={"archived": archived},
            )
        except (KeyError, ValueError) as exc:
            fail(str(exc), exc=exc)
            return
        if output is not None:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(markdown, encoding="utf-8")
            typer.echo(f"已导出：{output}")
            return
        typer.echo(markdown, nl=False)

    @export_app.command("documents")
    def export_documents(
        scope: Annotated[
            ExportScope,
            typer.Option("--scope", help="all / memories / profile"),
        ] = ExportScope.all,
        topic: str = typer.Option("", "--topic", "-t", help="仅导出指定主题"),
        output: Annotated[
            Path | None,
            typer.Option("--output", "-o", help="写入目标 Markdown 文件；省略时输出到标准输出"),
        ] = None,
        config: Path | None = config_option,
    ) -> None:
        """将画像和/或正式记忆导出为可读 Markdown。"""
        params: dict[str, Any] = {"scope": scope.value}
        if topic.strip():
            params["topic"] = topic
        try:
            markdown = get_service(config).request_text(
                "GET",
                "/api/documents/export.md",
                params=params,
            )
        except (KeyError, ValueError) as exc:
            fail(str(exc), exc=exc)
            return
        if output is not None:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(markdown, encoding="utf-8")
            typer.echo(f"已导出：{output}")
            return
        typer.echo(markdown, nl=False)

    app.add_typer(export_app, name="export")
