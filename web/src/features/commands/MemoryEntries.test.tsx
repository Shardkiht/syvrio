import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { api, ApiError } from '../../api/client';
import type { MemoryDetail, MemoryRow } from '../../types';
import { MemoryRows } from './MemoryEntries';

const original: MemoryRow = { id: 'mem-example', topic: 'notes', text: 'Original text', revision: 1 };
const other: MemoryRow = { id: 'mem-other', topic: 'notes', text: 'Second row', revision: 1 };
const conflict = new ApiError('Memory changed.', 'memory_changed', 409);
const unavailable = new ApiError('Memory unavailable.', 'memory_unavailable', 404);
const button = (name: string) => screen.getByRole<HTMLButtonElement>('button', { name });
afterEach(() => vi.restoreAllMocks());

type RowProps = Parameters<typeof MemoryRows>[0];

function renderRows(overrides: Partial<RowProps> = {}) {
  const props: RowProps = {
    rows: [original],
    topics: undefined,
    pattern: null,
    editingId: null,
    onStartEdit: vi.fn(),
    onCancelEdit: vi.fn(),
    onSaved: vi.fn(),
    detailId: null,
    onToggleDetail: vi.fn(),
    onDeprecated: vi.fn(),
    onOpenSource: undefined,
    showTopic: false,
    ...overrides,
  };
  const view = render(<MemoryRows {...props} />);
  return { props, view };
}

function openDraft() {
  const rendered = renderRows({ editingId: original.id });
  const input = screen.getByLabelText<HTMLTextAreaElement>('Memory text');
  fireEvent.change(input, { target: { value: 'My draft' } });
  return { ...rendered, input };
}

function confirmSave() {
  fireEvent.click(button('Save'));
  fireEvent.click(button('Confirm save'));
}

it('preserves the draft at each conflict and writes only after reviewing the latest revision again', async () => {
  const edit = vi.spyOn(api, 'editMemory').mockRejectedValueOnce(conflict).mockRejectedValueOnce(conflict)
    .mockResolvedValueOnce({ id: original.id });
  const read = vi.spyOn(api, 'memory')
    .mockResolvedValueOnce({ ...original, text: 'Second text', revision: 2 })
    .mockResolvedValueOnce({ ...original, text: 'Third text', revision: 3 });
  const { props, input } = openDraft();
  expect(read).not.toHaveBeenCalled();
  confirmSave();
  expect(await screen.findByText('Second text')).toBeTruthy();
  expect(input.value).toBe('My draft');
  expect(edit).toHaveBeenCalledTimes(1);
  fireEvent.change(input, { target: { value: 'Merged draft' } });
  confirmSave();
  expect(await screen.findByText('Third text')).toBeTruthy();
  expect(input.value).toBe('Merged draft');
  expect(edit).toHaveBeenCalledTimes(2);
  expect(screen.queryByText('Second text')).toBeNull();
  fireEvent.click(button('Save'));
  fireEvent.click(button('Back'));
  expect(edit).toHaveBeenCalledTimes(2);
  confirmSave();
  await waitFor(() => expect(props.onSaved).toHaveBeenCalledOnce());
  expect(edit.mock.calls).toEqual([
    [original.id, 'My draft', 1], [original.id, 'Merged draft', 2], [original.id, 'Merged draft', 3],
  ]);
});

it('lets the user retry the read without writing, and keeps a copyable draft if the target disappears', async () => {
  const edit = vi.spyOn(api, 'editMemory').mockRejectedValue(conflict);
  const read = vi.spyOn(api, 'memory').mockRejectedValueOnce(new Error('Network unavailable'))
    .mockRejectedValueOnce(unavailable);
  const { input } = openDraft();
  confirmSave();
  fireEvent.click(await screen.findByRole('button', { name: 'Retry loading' }));
  expect(await screen.findByText(/no longer available to edit/)).toBeTruthy();
  expect(button('Save').disabled).toBe(true);
  expect(input.value).toBe('My draft');
  expect(read).toHaveBeenCalledTimes(2);
  expect(edit).toHaveBeenCalledOnce();
});

it('recognizes an identical edit already saved elsewhere without creating another revision', async () => {
  const edit = vi.spyOn(api, 'editMemory').mockRejectedValue(conflict);
  vi.spyOn(api, 'memory').mockResolvedValue({ ...original, text: 'My draft', revision: 2 });
  openDraft();
  confirmSave();
  expect(await screen.findByText(/draft already matches saved revision 2/)).toBeTruthy();
  expect(button('Save').disabled).toBe(true);
  expect(edit).toHaveBeenCalledOnce();
});

it('blocks a stale save during refresh and cancels the read when its editor closes', async () => {
  vi.spyOn(api, 'editMemory').mockRejectedValue(conflict);
  let finish!: (row: MemoryRow) => void;
  const read = vi.spyOn(api, 'memory').mockReturnValue(new Promise(resolve => { finish = resolve; }));
  const { props, view, input } = openDraft();
  confirmSave();
  expect(await screen.findByText(/Loading the latest text/)).toBeTruthy();
  expect(button('Save').disabled).toBe(true);
  expect(input.value).toBe('My draft');
  const signal = read.mock.calls[0][1];
  view.rerender(<MemoryRows {...props} editingId={null} />);
  expect(signal.aborted).toBe(true);
  await act(async () => finish({ ...original, text: 'Obsolete response', revision: 2 }));
  expect(screen.queryByText('Obsolete response')).toBeNull();
  expect(screen.queryByLabelText('Memory text')).toBeNull();
});

it('starts editing from the body click, but never while text is selected', () => {
  const { props } = renderRows();
  const editable = screen.getAllByRole('button', { name: 'Edit' })[0];
  fireEvent.click(editable);
  expect(props.onStartEdit).toHaveBeenCalledWith(original.id);

  const selected = vi.spyOn(window, 'getSelection').mockReturnValue({ toString: () => 'Original' } as Selection);
  fireEvent.click(editable);
  expect(props.onStartEdit).toHaveBeenCalledOnce();
  selected.mockRestore();

  fireEvent.keyDown(editable, { key: 'Enter' });
  expect(props.onStartEdit).toHaveBeenCalledTimes(2);
});

it('keeps a single edit open at a time and toggles details through the row action', async () => {
  const detail: MemoryDetail = {
    id: original.id, topic: 'notes', topic_title: 'Notes', text: original.text, revision: 1, status: 'active',
    timestamp: '2026-01-05T10:00:00+00:00', context: null, supersedes: null, source: null, versions: [], chain: [],
  };
  vi.spyOn(api, 'memoryDetail').mockResolvedValue(detail);
  const { props, view } = renderRows({ rows: [original, other], detailId: original.id });
  expect(screen.getAllByRole('button', { name: 'Details' })).toHaveLength(2);
  fireEvent.click(screen.getAllByRole('button', { name: 'Details' })[1]);
  expect(props.onToggleDetail).toHaveBeenCalledWith(other.id);
  expect(await screen.findByRole('region', { name: 'Memory details' })).toBeTruthy();

  // 另一行处于编辑态时，本行的详情开关必须禁用。
  view.unmount();
  const editing = renderRows({ rows: [original, other], editingId: other.id });
  expect(editing.props.onToggleDetail).not.toHaveBeenCalled();
  // 编辑中的那一行渲染编辑器，不再有详情开关；其余行的开关被禁用。
  expect(screen.getByRole('textbox', { name: 'Memory text' })).toBeTruthy();
  const toggles = screen.getAllByRole('button', { name: 'Details' });
  expect(toggles).toHaveLength(1);
  for (const toggle of toggles) expect((toggle as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(toggles[0]);
  expect(editing.props.onToggleDetail).not.toHaveBeenCalled();
});

it('labels the topic on each row only when the caller asks for it', () => {
  renderRows({ rows: [original], showTopic: true, topics: [{ topic: 'notes', title: 'Notes', entries: 1 }] });
  const item = screen.getByRole('listitem');
  expect(within(item).getByText('Notes')).toBeTruthy();
});

it('asks before discarding an unsaved memory edit', () => {
  const { props } = openDraft();
  fireEvent.click(button('Cancel'));
  expect(props.onCancelEdit).not.toHaveBeenCalled();
  const dialog = screen.getByRole('alertdialog', { name: 'Confirm discard changes' });
  expect(document.activeElement).toBe(within(dialog).getByRole('button', { name: 'Back' }));
  fireEvent.click(within(dialog).getByRole('button', { name: 'Back' }));
  expect(screen.queryByRole('alertdialog')).toBeNull();

  fireEvent.keyDown(screen.getByRole('textbox', { name: 'Memory text' }), { key: 'Escape' });
  const again = screen.getByRole('alertdialog', { name: 'Confirm discard changes' });
  fireEvent.click(within(again).getByRole('button', { name: 'Discard changes' }));
  expect(props.onCancelEdit).toHaveBeenCalledOnce();
});
