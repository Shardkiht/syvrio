from __future__ import annotations

import asyncio
import threading
from io import BytesIO

import pytest
from textual.widgets import Button, TextArea

from syvrio.backend.entries.http.models import HealthResponse
from syvrio.backend.infra.persistence.attachment_policy import ATTACHMENT_POLICY
from syvrio.backend.infra.persistence.attachments import AttachmentBatch
from syvrio.backend.infra.persistence.documents import DocumentError
from syvrio.clients.tui.screens.attachments import AttachmentScreen

pytestmark = pytest.mark.ui


@pytest.mark.parametrize(
    ("names", "message"),
    [
        (["wrong.bin"], "format"),
        (["empty.txt"], "Empty"),
        ([f"f{i}.txt" for i in range(9)], "at most 8"),
    ],
)
def test_picker_and_upload_reject_same_selection(tmp_path, names, message):
    files = [tmp_path / name for name in names]
    for path in files:
        path.write_bytes(b"" if path.name == "empty.txt" else path.name.encode())
    policy = HealthResponse(version="test", provider="test", model="test").attachment_policy
    screen = AttachmentScreen(policy, ())
    with pytest.raises(DocumentError, match=message):
        screen._select_files(files)
    with pytest.raises(DocumentError, match=message):
        AttachmentBatch.stage(
            tmp_path / "uploads", [(p.name, BytesIO(p.read_bytes())) for p in files]
        )


def test_picker_uses_advertised_limits_after_content_deduplication(tmp_path):
    policy = ATTACHMENT_POLICY.model_copy(
        update={
            "extensions": (".custom",),
            "max_file_bytes": 6,
            "max_files": 2,
            "max_batch_bytes": 7,
        }
    )
    first, copy, second, large = [tmp_path / (name + ".custom") for name in ("a", "b", "c", "d")]
    first.write_bytes(b"abc")
    copy.write_bytes(b"abc")
    second.write_bytes(b"defg")
    large.write_bytes(b"1234567")
    screen = AttachmentScreen(policy, (first,))
    assert screen._select_files([copy, second]) == (first, second)
    with pytest.raises(DocumentError, match="each"):
        screen._select_files([large])
    large.write_bytes(b"12345")
    with pytest.raises(DocumentError, match="per message"):
        screen._select_files([large])


class _Pressed:
    def __init__(self, button: Button) -> None:
        self.button = button

    def stop(self) -> None:
        pass


@pytest.mark.parametrize("mode", ["unmounted", "covered"])
@pytest.mark.parametrize("fails", [False, True])
async def test_attachment_picker_ignores_completion_after_screen_replaced(
    tmp_path, layout_app, monkeypatch, mode, fails
):
    from syvrio.clients.tui.widgets import PickScreen

    app = layout_app
    target = tmp_path / "note.txt"
    target.write_text("hello")
    screen = AttachmentScreen(ATTACHMENT_POLICY, ())
    entered, release = threading.Event(), threading.Event()

    def slow_select(paths):
        entered.set()
        assert release.wait(5)
        if fails:
            raise OSError("unreadable file")
        return tuple(paths)

    notices: list[str] = []
    dismissed: list[object] = []
    monkeypatch.setattr(screen, "_select_files", slow_select)
    monkeypatch.setattr(screen, "notify", lambda message, **kwargs: notices.append(message))
    monkeypatch.setattr(screen, "dismiss", lambda result=None: dismissed.append(result))
    async with app.run_test() as pilot:
        app.push_screen(screen)
        await pilot.pause()
        screen.query_one(TextArea).load_text(str(target))
        button = screen.query_one("#attach-selected", Button)
        task = asyncio.create_task(screen.on_button_pressed(_Pressed(button)))
        assert await asyncio.to_thread(entered.wait, 5)
        if mode == "unmounted":
            await app.pop_screen()
        else:
            await app.push_screen(PickScreen("Cover", [("ok", True)], lambda _: None))
        await pilot.pause()
        release.set()
        await task
        await pilot.pause()
        assert dismissed == []
        assert notices == []
        assert button.disabled is True
