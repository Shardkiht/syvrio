import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import type { MemoryPage } from '../../types';
import { TopicBrowser } from './TopicBrowser';

const topics = [
  { topic: 'library/reading', title: 'Reading notes', entries: 2 },
  { topic: 'crafts/reading', title: 'Pattern reading', entries: 1 },
  { topic: 'crafts/materials', title: 'Materials', entries: 0 },
];
const reading: MemoryPage = {
  next: null,
  entries: [
    { id: 'mem-sample-a', topic: 'library/reading', revision: 1, text: 'First line.\n  Indented line.' },
    { id: 'mem-sample-b', topic: 'library/reading', revision: 1, text: 'Keep **literal markers**.' },
  ],
};

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

describe('TopicBrowser', () => {
  it('groups by category, filters by title or path, and reopens the list at the selected row', async () => {
    const readTopics = vi.fn();
    const readTopic = vi.spyOn(api, 'memories').mockReset().mockResolvedValue(reading);
    render(<TopicBrowser onOpenDocument={vi.fn()} initialTopics={topics} readTopics={readTopics} onClose={vi.fn()} />);
    expect(screen.getAllByRole('heading', { level: 3 }).map((item) => item.textContent)).toEqual(['library', 'crafts']);
    expect(screen.getByRole('button', { name: 'Materials 0 entries' })).toBeTruthy();
    const input = screen.getByRole<HTMLInputElement>('searchbox');
    fireEvent.change(input, { target: { value: 'CRAFTS' } });
    expect(screen.queryByRole('button', { name: /Reading notes/ })).toBeNull();
    expect(screen.getByRole('heading', { name: 'crafts' }).querySelector('mark')?.textContent).toBe('crafts');
    fireEvent.change(input, { target: { value: 'TS/REA' } });
    const pathMatch = screen.getByRole('button', { name: /Pattern reading/ });
    expect(pathMatch.querySelector('small mark')?.textContent).toBe('ts/rea');
    fireEvent.change(input, { target: { value: 'Reading notes' } });
    const list = screen.getByRole('region', { name: 'Topic list' });
    list.scrollTop = 115;
    fireEvent.keyDown(input, { key: 'ArrowDown' });
    const row = screen.getByRole('button', { name: 'Reading notes 2 entries' });
    expect(row.querySelector('mark')?.textContent).toBe('Reading notes');
    expect(document.activeElement).toBe(row);
    fireEvent.click(row);
    expect(readTopic).toHaveBeenCalledWith(topics[0].topic, '', '', expect.any(AbortSignal));
    const back = screen.getByRole('button', { name: 'Back to documents' });
    expect(document.activeElement).toBe(back);
    const entries = await screen.findAllByRole('listitem');
    expect(entries.map((item) => item.querySelector('p')?.textContent)).toEqual(reading.entries.map((entry) => entry.text));
    fireEvent.click(back);
    expect(input.value).toBe('Reading notes');
    expect(list.scrollTop).toBe(115);
    expect(document.activeElement).toBe(row);
    expect(readTopics).not.toHaveBeenCalled();
    fireEvent.change(input, { target: { value: 'unmatched' } });
    expect(screen.getByText('No matching topics.')).toBeTruthy();
  });

  it('loads the directory only when navigating back from a direct topic command', async () => {
    const catalog = deferred<typeof topics>();
    const readTopics = vi.fn(() => catalog.promise);
    const readTopic = vi.spyOn(api, 'memories').mockReset().mockResolvedValue(reading);
    const close = vi.fn();
    render(<TopicBrowser onOpenDocument={vi.fn()} initialTopic="library/reading" readTopics={readTopics} onClose={close} />);
    expect(screen.getByRole('heading', { name: 'reading' })).toBeTruthy();
    expect(await screen.findByText(reading.entries[1].text)).toBeTruthy();
    expect(readTopics).not.toHaveBeenCalled();
    expect(readTopic).toHaveBeenCalledOnce();
    fireEvent.click(screen.getByRole('button', { name: 'Back to documents' }));
    expect(readTopics).toHaveBeenCalledOnce();
    await act(async () => catalog.resolve(topics));
    expect(screen.getByRole('button', { name: /Materials/ })).toBeTruthy();
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
    expect(close).toHaveBeenCalledOnce();
  });

  it('keeps late content from a previous selection out of the current detail', async () => {
    const first = deferred<MemoryPage>();
    const second = deferred<MemoryPage>();
    vi.spyOn(api, 'memories').mockReset().mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    render(<TopicBrowser onOpenDocument={vi.fn()} initialTopics={topics} readTopics={vi.fn()} onClose={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: /Reading notes/ }));
    expect(screen.getByRole('status').textContent).toBe('Loading entries…');
    fireEvent.click(screen.getByRole('button', { name: 'Back to documents' }));
    fireEvent.click(screen.getByRole('button', { name: /Pattern reading/ }));
    await act(async () => first.resolve(reading));
    expect(screen.getByRole('status').textContent).toBe('Loading entries…');
    await act(async () => second.resolve({ next: null, entries: [] }));
    expect(screen.getByText('No entries in this topic.')).toBeTruthy();
    expect(screen.queryByText(reading.entries[1].text)).toBeNull();
  });

  it('retries list and detail failures in place and gives keyboard users a close control', async () => {
    const readTopics = vi.fn().mockRejectedValueOnce(new Error('Temporary outage.')).mockResolvedValueOnce(topics);
    const readTopic = vi.spyOn(api, 'memories').mockReset().mockRejectedValueOnce(new Error('Try again.')).mockResolvedValueOnce(reading);
    const onClose = vi.fn();
    render(<TopicBrowser onOpenDocument={vi.fn()} readTopics={readTopics} onClose={onClose} />);
    expect(screen.getByRole('status').textContent).toBe('Loading topics…');
    expect((await screen.findByRole('alert')).textContent).toContain('Temporary outage.');
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(document.activeElement).toBe(screen.getByRole('dialog'));
    fireEvent.click(await screen.findByRole('button', { name: /Reading notes/ }));
    expect((await screen.findByRole('alert')).textContent).toContain('Try again.');
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    const region = screen.getByRole('region', { name: 'Topic entries' });
    expect(await within(region).findByText(reading.entries[1].text)).toBeTruthy();
    expect(readTopic.mock.calls.map(([topic]) => topic)).toEqual([topics[0].topic, topics[0].topic]);
    fireEvent.click(screen.getByRole('button', { name: 'Close documents' }));
    expect(onClose).toHaveBeenCalledOnce();
  });

  it('keeps the cached list visible while refreshing, replaces it in place, and offers retry on failure', () => {
    const onRetryTopics = vi.fn();
    const { rerender } = render(
      <TopicBrowser onOpenDocument={vi.fn()} initialTopics={topics} loading readTopics={vi.fn()} onClose={vi.fn()} />,
    );
    expect(screen.getByText('Refreshing…')).toBeTruthy();
    rerender(
      <TopicBrowser onOpenDocument={vi.fn()} initialTopics={[...topics, { topic: 'crafts/foam', title: 'Foam', entries: 3 }]} readTopics={vi.fn()} onClose={vi.fn()} />,
    );
    expect(screen.getByRole('button', { name: 'Foam 3 entries' })).toBeTruthy();
    expect(screen.queryByText('Refreshing…')).toBeNull();
    rerender(
      <TopicBrowser onOpenDocument={vi.fn()} initialTopics={topics} loadError="Temporary outage." onRetryTopics={onRetryTopics} readTopics={vi.fn()} onClose={vi.fn()} />,
    );
    expect(screen.getByRole('button', { name: 'Materials 0 entries' })).toBeTruthy();
    expect(screen.getByRole('alert').textContent).toContain('Temporary outage.');
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(onRetryTopics).toHaveBeenCalledOnce();
  });

  it('shows only the retryable error when the first load fails with nothing cached', () => {
    const onRetryTopics = vi.fn();
    render(<TopicBrowser onOpenDocument={vi.fn()} loadError="Temporary outage." onRetryTopics={onRetryTopics} readTopics={vi.fn().mockResolvedValue([])} onClose={vi.fn()} />);
    expect(screen.getByRole('alert').textContent).toContain('Temporary outage.');
    expect(screen.queryByText('Loading topics…')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(onRetryTopics).toHaveBeenCalledOnce();
  });

  it('searches all memory text and requests only the selected page', async () => {
    const read = vi.spyOn(api, 'memories').mockReset().mockResolvedValue({ ...reading, next: 'cursor' });
    render(<TopicBrowser onOpenDocument={vi.fn()} initialTopic="" readTopics={vi.fn()} onClose={vi.fn()} />);
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'seed' } });
    fireEvent.click(await screen.findByRole('button', { name: 'Next' }));
    expect(read).toHaveBeenLastCalledWith('', 'seed', 'cursor', expect.any(AbortSignal));
    fireEvent.click(screen.getByRole('button', { name: 'Previous' }));
    expect(read).toHaveBeenLastCalledWith('', 'seed', '', expect.any(AbortSignal));
    expect(await screen.findByText('Keep **literal markers**.')).toBeTruthy();
  });

  it('marks literal memory matches in the original text and keeps editing plain text', async () => {
    const text = '玻璃[A].É\n  玻璃[a].É <mark>玻璃[a].é</mark>';
    vi.spyOn(api, 'memories').mockReset().mockResolvedValue({
      next: null, entries: [{ ...reading.entries[0], text }],
    });
    render(<TopicBrowser onOpenDocument={vi.fn()} initialTopic="" readTopics={vi.fn()} onClose={vi.fn()} />);
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: ' 玻璃[a].É ' } });
    const item = await screen.findByRole('listitem');
    const body = item.querySelector('p')!;
    expect(body.textContent).toBe(text);
    expect([...body.querySelectorAll('mark')].map(mark => mark.textContent)).toEqual(['玻璃[A].É', '玻璃[a].É']);
    fireEvent.click(within(item).getByRole('button', { name: 'Edit' }));
    expect(screen.getByLabelText<HTMLTextAreaElement>('Memory text').value).toBe(text);
  });

  it('keeps a manual edit inline and only writes after confirmation', async () => {
    vi.spyOn(api, 'memories').mockReset().mockResolvedValue(reading);
    const edit = vi.spyOn(api, 'editMemory').mockResolvedValue({ id: reading.entries[0].id });
    render(<TopicBrowser onOpenDocument={vi.fn()} initialTopic="library/reading" readTopics={vi.fn()} onClose={vi.fn()} />);
    fireEvent.click((await screen.findAllByRole('button', { name: 'Edit' }))[0]);
    const input = screen.getByLabelText<HTMLTextAreaElement>('Memory text');
    expect(input.value).toBe(reading.entries[0].text);
    expect(screen.getByRole<HTMLInputElement>('searchbox').disabled).toBe(true);
    fireEvent.change(input, { target: { value: 'Updated note' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(edit).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Back' }));
    expect(input.value).toBe('Updated note');
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm save' }));
    expect(await screen.findByText('Memory saved.')).toBeTruthy();
    expect(edit).toHaveBeenCalledWith(reading.entries[0].id, 'Updated note', 1);
    expect(screen.getByRole<HTMLInputElement>('searchbox').disabled).toBe(false);
  });

  it('adds a memory from an empty library after reviewing the topic and text', async () => {
    vi.spyOn(api, 'memories').mockReset().mockResolvedValue({ entries: [], next: null });
    const add = vi.spyOn(api, 'addMemory').mockResolvedValue({ id: 'synthetic' });
    render(<TopicBrowser onOpenDocument={vi.fn()} initialTopics={[]} readTopics={vi.fn().mockResolvedValue([])} onClose={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: 'All memories' }));
    fireEvent.click(screen.getByRole('button', { name: 'Add memory' }));
    fireEvent.change(screen.getByLabelText('Topic'), { target: { value: 'notes' } });
    fireEvent.change(screen.getByLabelText('Memory text'), { target: { value: 'Synthetic memory' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(add).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Confirm save' }));
    expect(await screen.findByText('Memory saved.')).toBeTruthy();
    expect(add).toHaveBeenCalledWith('notes', 'Synthetic memory', expect.stringMatching(/^[a-f0-9]{32}$/));
  });

  it('distinguishes an empty catalog from an unloaded catalog', () => {
    const readTopics = vi.fn();
    render(<TopicBrowser onOpenDocument={vi.fn()} initialTopics={[]} readTopics={readTopics} onClose={vi.fn()} />);
    expect(screen.getByText('No topics yet.')).toBeTruthy();
    expect(screen.queryByRole('searchbox')).toBeNull();
    expect(readTopics).not.toHaveBeenCalled();
  });

  it('edits and resets SOUL.md inside Documents with two-step confirmation and token limit notice', async () => {
    const defaultText = '你是用户的个人记忆助手。';
    const initial = {
      text: '你是研究助手。',
      exists: true,
      default_text: defaultText,
      tokens: 7,
      max_tokens: 2000,
      truncated: false,
    };
    const readSoul = vi.spyOn(api, 'soul').mockReset().mockResolvedValue(initial);
    const saveSoul = vi.spyOn(api, 'saveSoul').mockReset()
      .mockResolvedValueOnce({ ...initial, text: '你是克制的架构评审助手。', tokens: 12 })
      .mockResolvedValueOnce({ ...initial, text: defaultText, tokens: 11 });

    render(<TopicBrowser onOpenDocument={vi.fn()} initialTopics={topics} readTopics={vi.fn()} onClose={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: 'Soul' }));
    expect(readSoul).toHaveBeenCalledOnce();
    const editor = await screen.findByLabelText<HTMLTextAreaElement>('SOUL.md content');
    expect(editor.value).toBe('你是研究助手。');
    expect(screen.getByText('7 / 2000 tokens')).toBeTruthy();
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Save' }).disabled).toBe(true);

    // 超过 2000 token 时给出截断提示。
    fireEvent.change(editor, { target: { value: '中'.repeat(2100) } });
    expect(screen.getByText(/Exceeds 2000 tokens/)).toBeTruthy();

    // 修改正文并走二次确认保存；默认焦点放在 Back。
    fireEvent.change(editor, { target: { value: '你是克制的架构评审助手。' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(saveSoul).not.toHaveBeenCalled();
    const backBtn = screen.getByRole('button', { name: 'Back' });
    expect(document.activeElement).toBe(backBtn);
    expect(editor.readOnly).toBe(true);
    fireEvent.click(backBtn);
    expect(editor.readOnly).toBe(false);

    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm save' }));
    expect(await screen.findByText(/SOUL\.md saved/)).toBeTruthy();
    expect(saveSoul).toHaveBeenNthCalledWith(1, '你是克制的架构评审助手。');
    expect(screen.getByText('12 / 2000 tokens')).toBeTruthy();

    // 恢复默认人设同样需要二次确认。
    fireEvent.click(screen.getByRole('button', { name: 'Reset to default' }));
    expect(saveSoul).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: 'Confirm reset' }));
    expect(await screen.findByText(/SOUL\.md reset to default/)).toBeTruthy();
    expect(saveSoul).toHaveBeenNthCalledWith(2, defaultText);
    expect(editor.value).toBe(defaultText);
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Reset to default' }).disabled).toBe(true);
  });

  it('retries SOUL.md load failures in place and preserves draft on save error', async () => {
    const initial = {
      text: '',
      exists: false,
      default_text: 'Default persona',
      tokens: 0,
      max_tokens: 2000,
      truncated: false,
    };
    const readSoul = vi.spyOn(api, 'soul').mockReset()
      .mockRejectedValueOnce(new Error('Disk unavailable.'))
      .mockResolvedValueOnce(initial);
    vi.spyOn(api, 'saveSoul').mockReset().mockRejectedValueOnce(new Error('Write failed.'));

    render(<TopicBrowser onOpenDocument={vi.fn()} initialTopics={topics} readTopics={vi.fn()} onClose={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: 'Soul' }));
    expect((await screen.findByRole('alert')).textContent).toContain('Disk unavailable.');
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    const editor = await screen.findByLabelText<HTMLTextAreaElement>('SOUL.md content');
    expect(readSoul).toHaveBeenCalledTimes(2);
    expect(screen.getByText(/Empty content falls back/)).toBeTruthy();

    fireEvent.change(editor, { target: { value: 'Unsaved draft' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm save' }));
    expect((await screen.findByRole('alert')).textContent).toContain('Write failed.');
    expect(editor.value).toBe('Unsaved draft');
  });
});
