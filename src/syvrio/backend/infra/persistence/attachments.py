"""先在本地暂存符合限制的上传文件，再将整批文件绑定到同一条会话消息。"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
import re
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from stat import S_ISREG
from typing import BinaryIO
from uuid import uuid4

from PIL import Image

from ..base.paths import SyvrioPaths
from ..security.secrets import redact_secrets
from .attachment_objects import original_path, protect_upload, publish
from .attachment_policy import ATTACHMENT_POLICY, IMAGE_TYPES
from .document_cache import cached_document_text, document_suffix, store_document_text
from .documents import DocumentError, read_document

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")


@dataclass(frozen=True)
class Attachment:
    id: str
    name: str
    size: int
    media_type: str
    sha256: str

    @property
    def filename(self) -> str:
        return self.id + Path(self.name).suffix.lower()

    def path(self, root: Path, folder: Path) -> Path:
        if (
            self.id != self.sha256 and not re.fullmatch(r"[a-f0-9]{32}", self.id)
        ) or PureWindowsPath(self.name).name != self.name:
            raise DocumentError("Invalid attachment metadata.")
        if folder == root:
            return original_path(root, self.sha256)
        return folder / self.filename

    def available_path(self, root: Path, folder: Path) -> Path:
        path = self.path(root, folder)
        error = "Attachment is missing or changed. Restore the matching attachment archive."
        if path.resolve() != path:
            raise DocumentError(error)
        try:
            info = path.stat()
        except OSError as exc:
            raise DocumentError(error) from exc
        if (
            not S_ISREG(info.st_mode)
            or not 0 < info.st_size == self.size <= ATTACHMENT_POLICY.max_file_bytes
        ):
            raise DocumentError(error)
        return path

    def verify(
        self, root: Path, folder: Path, copy_to: Callable[[bytes], object] | None = None
    ) -> os.stat_result:
        path = self.available_path(root, folder)
        unavailable = "Attachment is missing or changed. Restore the matching attachment archive."
        with path.open("rb") as source:
            stat = os.fstat(source.fileno())
            if stat.st_size != self.size:
                raise DocumentError(unavailable)
            if copy_to is None:
                digest = hashlib.file_digest(source, "sha256")
            else:
                # 快照与校验取自同一批字节，并限制原件同时被追加时的复制量。
                digest = hashlib.sha256()
                copied = 0
                while chunk := source.read(256 * 1024):
                    copied += len(chunk)
                    if copied > self.size:
                        raise DocumentError(unavailable)
                    digest.update(chunk)
                    copy_to(chunk)
                if copied != self.size:
                    raise DocumentError(unavailable)
            if digest.hexdigest() != self.sha256:
                raise DocumentError(
                    "Attachment checksum mismatch. Restore the matching attachment archive."
                )
            return stat


def _directory(root: Path, *parts: str) -> Path:
    if not all(_ID.fullmatch(part) for part in parts):
        raise DocumentError("Invalid attachment identifier.")
    path = root
    for part in ("", *parts):
        path = path / part
        if path.resolve() != path:
            raise DocumentError("Attachment directories must stay inside the Vault.")
    return path


@dataclass
class AttachmentBatch:
    root: Path
    folder: Path
    files: tuple[Attachment, ...]

    @classmethod
    def stage(cls, root: Path, streams: Iterable[tuple[str, BinaryIO]]) -> AttachmentBatch:
        # 并发首次上传时，先创建共享目录，再校验其实际路径，避免在另一个请求创建目录时解析它。
        _directory(root.parent)
        root.mkdir(parents=True, exist_ok=True)
        incoming = _directory(root) / ".incoming"
        incoming.mkdir(exist_ok=True)
        folder = _directory(incoming, uuid4().hex)
        folder.mkdir()
        paths: list[Path] = []
        files: list[Attachment] = []
        seen: set[str] = set()
        total = 0
        try:
            for name, stream in streams:
                suffix = Path(name).suffix.lower()
                ATTACHMENT_POLICY.validate_name(name)
                identifier = uuid4().hex
                path = folder / (identifier + suffix)
                size = 0
                digest = hashlib.sha256()
                with path.open("xb") as output:
                    paths.append(path)
                    while chunk := stream.read(256 * 1024):
                        size += len(chunk)
                        ATTACHMENT_POLICY.validate_size(size)
                        output.write(chunk)
                        digest.update(chunk)
                    output.flush()
                    os.fsync(output.fileno())
                ATTACHMENT_POLICY.validate_size(size)
                media = "application/octet-stream"
                if suffix in IMAGE_TYPES:
                    try:
                        with Image.open(path) as img:
                            if (
                                not img.format
                                or img.format.lower() != IMAGE_TYPES[suffix]
                                or img.width * img.height > 40_000_000
                            ):
                                raise DocumentError("Image format or dimensions are unsupported.")
                            img.verify()
                    except (ValueError, OSError, Image.DecompressionBombError) as exc:
                        raise DocumentError("Invalid or oversized image attachment.") from exc
                    media = "image/" + IMAGE_TYPES[suffix]
                checksum = digest.hexdigest()
                if checksum in seen:
                    path.unlink()
                    continue
                total += size
                ATTACHMENT_POLICY.validate_batch(len(files) + 1, total)
                item = Attachment(checksum, name, size, media, checksum)
                final = folder / item.filename
                path.rename(final)
                paths.append(final)
                files.append(item)
                seen.add(checksum)
            if not files:
                raise DocumentError("Select at least one attachment.")
        except BaseException:
            for path in paths:
                path.unlink(missing_ok=True)
            folder.rmdir()
            raise
        return cls(root, folder, tuple(files))

    @contextmanager
    def sending(self, paths):
        try:
            with protect_upload(paths, self.files):
                for item in self.files:
                    if self.folder == self.root:
                        # 两次发送之间最后一条引用可能已删除，须在占用生效后再核对原件。
                        item.available_path(self.root, self.root)
                    else:
                        publish(paths, item, self.folder / item.filename)
                yield
        except BaseException:
            self.discard()
            raise
        self._finish()

    def _finish(self):
        try:
            self.discard()
        except OSError:
            logging.getLogger(__name__).warning(
                "Committed attachment staging cleanup deferred until restart", exc_info=True
            )
        self.folder = self.root

    def discard(self):
        if self.folder == self.root:
            return
        if self.folder.parent != self.root / ".incoming" or self.folder.resolve() != self.folder:
            raise DocumentError("Invalid attachment staging directory.")
        for item in self.files:
            (self.folder / item.filename).unlink(missing_ok=True)
        self.folder.rmdir()

    def parse_documents(self, paths: SyvrioPaths) -> None:
        """上传后立即抽取文档附件文本并写入 Runtime 缓存，后续读取直接复用。"""
        for item in self.files:
            if item.media_type.startswith("image/"):
                continue
            path = item.path(self.root, self.folder)
            suffix = document_suffix(path, item.name)
            if cached_document_text(paths, digest=item.sha256, suffix=suffix) is not None:
                continue
            try:
                text = redact_secrets(read_document(path, filename=item.name))
            except DocumentError as exc:
                raise DocumentError(f"{item.name}: {exc}") from exc
            store_document_text(paths, digest=item.sha256, suffix=suffix, text=text)

    def documents(self) -> dict[str, Path]:
        # 用位置区分显示名称相同的两个上传文件。
        return {
            f"{index}. {item.name}": item.path(self.root, self.folder)
            for index, item in enumerate(self.files, 1)
            if not item.media_type.startswith("image/")
        }

    @staticmethod
    def copy_original(
        root: Path,
        record: dict,
        destination: Callable[[bytes], object],
    ) -> tuple[Attachment, os.stat_result]:
        folder = root
        item = Attachment(**record)
        return item, item.verify(root, folder, destination)

    @classmethod
    def restore(cls, root: Path, records: list[dict]) -> AttachmentBatch:
        folder = root
        files = tuple(Attachment(**record) for record in records)
        for item in files:
            item.verify(root, folder)
        return cls(root, folder, files)

    def model_content(self, text: str) -> str | list[dict]:
        docs = self.documents()
        if docs:
            header = "附件文档（使用 read_file 查看）：\n" + "\n".join(docs)
            text = f"{text}\n\n{header}" if text else header
        parts: list[dict] = [{"type": "text", "text": text}] if text else []
        for item in self.files:
            if item.media_type.startswith("image/"):
                data = base64.b64encode(item.path(self.root, self.folder).read_bytes()).decode(
                    "ascii"
                )
                parts.extend(
                    [
                        {"type": "text", "text": item.name},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:{item.media_type};base64,{data}"},
                        },
                    ]
                )
        return parts if len(parts) > 1 else text
