import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { QueuedStrip } from './QueuedStrip';

describe('QueuedStrip', () => {
  it('supports inline editing, promoting to insert, and removing queued messages', async () => {
    const onEdit = vi.fn().mockResolvedValue(undefined);
    const onInsert = vi.fn().mockResolvedValue(undefined);
    const onRemove = vi.fn().mockResolvedValue(undefined);

    render(
      <QueuedStrip
        items={[
          { turnId: 11, text: 'First queued message' },
          { turnId: 12, text: 'With attachment', hasAttachments: true },
        ]}
        busy
        onEdit={onEdit}
        onInsert={onInsert}
        onRemove={onRemove}
      />,
    );

    expect(screen.getByRole('status').textContent).toContain('2 queued');
    expect((screen.getByLabelText('Insert queued message 1 now') as HTMLButtonElement).disabled).toBe(false);
    expect((screen.getByLabelText('Insert queued message 2 now') as HTMLButtonElement).disabled).toBe(true);

    // 就地编辑第一条并按 Enter 保存。
    fireEvent.click(screen.getByLabelText('Edit queued message 1'));
    const editor = screen.getByLabelText('Edit queued message 1') as HTMLTextAreaElement;
    expect(editor.value).toBe('First queued message');
    fireEvent.change(editor, { target: { value: 'Updated queued text' } });
    fireEvent.keyDown(editor, { key: 'Enter' });
    await waitFor(() => expect(onEdit).toHaveBeenCalledWith(11, 'Updated queued text'));

    // 一键立即插队；删除先原地确认，默认焦点在取消按钮。
    fireEvent.click(screen.getByLabelText('Insert queued message 1 now'));
    await waitFor(() => expect(onInsert).toHaveBeenCalledWith(11));

    fireEvent.click(screen.getByLabelText('Remove queued message 2'));
    expect(onRemove).not.toHaveBeenCalled();
    const dialog = screen.getByRole('alertdialog', { name: 'Confirm remove queued message' });
    expect(document.activeElement).toBe(within(dialog).getByRole('button', { name: 'Cancel' }));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('alertdialog')).toBeNull();
    expect(onRemove).not.toHaveBeenCalled();

    fireEvent.click(screen.getByLabelText('Remove queued message 2'));
    const confirm = screen.getByRole('alertdialog', { name: 'Confirm remove queued message' });
    fireEvent.click(within(confirm).getByRole('button', { name: 'Remove' }));
    await waitFor(() => expect(onRemove).toHaveBeenCalledWith(12));
  });

  it('keeps draft and shows inline error when saving a queued edit fails', async () => {
    const onEdit = vi.fn().mockRejectedValue(new Error('This message is no longer queued.'));
    render(
      <QueuedStrip
        items={[{ turnId: 21, text: 'Original' }]}
        busy
        onEdit={onEdit}
      />,
    );

    fireEvent.click(screen.getByLabelText('Edit queued message 1'));
    const editor = screen.getByLabelText('Edit queued message 1') as HTMLTextAreaElement;
    fireEvent.change(editor, { target: { value: 'Edited' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(editor.value).toBe('Edited');
  });

  it('allows manually sending individual or all queued items when paused and idle', async () => {
    const onInsert = vi.fn().mockResolvedValue(undefined);
    const onResume = vi.fn().mockResolvedValue(undefined);
    render(
      <QueuedStrip
        items={[
          { turnId: 31, text: 'Paused one' },
          { turnId: 32, text: 'Paused with file', hasAttachments: true },
        ]}
        paused
        busy={false}
        onInsert={onInsert}
        onResume={onResume}
      />,
    );

    const sendFirst = screen.getByLabelText('Send queued message 1 now') as HTMLButtonElement;
    const sendSecond = screen.getByLabelText('Send queued message 2 now') as HTMLButtonElement;
    expect(sendFirst.disabled).toBe(false);
    expect(sendSecond.disabled).toBe(false);

    fireEvent.click(sendSecond);
    await waitFor(() => expect(onInsert).toHaveBeenCalledWith(32));

    fireEvent.click(screen.getByRole('button', { name: 'Send queued' }));
    await waitFor(() => expect(onResume).toHaveBeenCalledOnce());
  });

  it('surfaces a resume failure inline and clears it once the next send succeeds', async () => {
    const onResume = vi.fn().mockRejectedValueOnce(new Error('Queue is no longer paused.'));
    render(
      <QueuedStrip items={[{ turnId: 41, text: 'Paused one' }]} paused busy={false} onResume={onResume} />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'Send queued' }));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('Queue is no longer paused.');
    await waitFor(() => expect(onResume).toHaveBeenCalledOnce());

    onResume.mockResolvedValueOnce(undefined);
    fireEvent.click(screen.getByRole('button', { name: 'Send queued' }));
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
  });

  it('clears a stale resume error when the queue unpauses or empties', async () => {
    const onResume = vi.fn().mockRejectedValueOnce(new Error('Queue is no longer paused.'));
    const { rerender } = render(
      <QueuedStrip items={[{ turnId: 42, text: 'Paused item' }]} paused busy={false} onResume={onResume} />,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Send queued' }));
    expect(await screen.findByRole('alert')).toBeTruthy();

    rerender(<QueuedStrip items={[{ turnId: 42, text: 'Paused item' }]} paused={false} busy={false} onResume={onResume} />);
    expect(screen.queryByRole('alert')).toBeNull();

    rerender(<QueuedStrip items={[{ turnId: 42, text: 'Paused item' }]} paused busy={false} onResume={onResume} />);
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('does not save an edit while the IME composition is in progress', async () => {
    const onEdit = vi.fn().mockResolvedValue(undefined);
    render(<QueuedStrip items={[{ turnId: 51, text: 'Original' }]} busy onEdit={onEdit} />);

    fireEvent.click(screen.getByLabelText('Edit queued message 1'));
    const editor = screen.getByLabelText('Edit queued message 1') as HTMLTextAreaElement;
    fireEvent.change(editor, { target: { value: 'ni' } });
    fireEvent.keyDown(editor, { key: 'Enter', keyCode: 229, isComposing: true });
    expect(onEdit).not.toHaveBeenCalled();

    fireEvent.keyDown(editor, { key: 'Enter', keyCode: 13 });
    await waitFor(() => expect(onEdit).toHaveBeenCalledWith(51, 'ni'));
  });
});
