import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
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

beforeEach(() => {
  vi.spyOn(api, 'documentCounts').mockResolvedValue({
    confirmed_inferences: 0, deprecated_inferences: 0, inferences: 0,
  });
});
afterEach(() => vi.restoreAllMocks());

describe('TopicBrowser', () => {
  it('groups collapsible topic cards by category and loads no memory content until one is expanded', async () => {
    const readTopics = vi.fn();
    const readTopic = vi.spyOn(api, 'memories').mockReset().mockResolvedValue(reading);
    render(<TopicBrowser onRun={vi.fn()} initialTopics={topics} readTopics={readTopics} onClose={vi.fn()} />);
    expect(screen.getAllByRole('heading', { level: 3 }).map((item) => item.textContent)).toEqual(['library 1', 'crafts 2']);
    expect(screen.getByRole('button', { name: 'Materials 0 entries' })).toBeTruthy();
    expect(readTopic).not.toHaveBeenCalled();
    expect(readTopics).not.toHaveBeenCalled();

    const toggle = screen.getByRole('button', { name: 'Reading notes 2 entries' });
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    fireEvent.click(toggle);
    expect(toggle.getAttribute('aria-expanded')).toBe('true');
    expect(readTopic).toHaveBeenCalledWith('library/reading', '', '', expect.any(AbortSignal), 25);
    const items = await screen.findAllByRole('listitem');
    expect(items.map((item) => item.querySelector('p')?.textContent)).toEqual(reading.entries.map((entry) => entry.text));
  });

  it('appends the next page with the remaining count and keeps loaded entries across collapse and expand', async () => {
    const read = vi.spyOn(api, 'memories').mockReset()
      .mockResolvedValueOnce({ entries: [reading.entries[0]], next: 'cursor' })
      .mockResolvedValueOnce({ entries: [reading.entries[1]], next: null });
    render(<TopicBrowser onRun={vi.fn()} initialTopics={topics} readTopics={vi.fn()} onClose={vi.fn()} />);
    const toggle = screen.getByRole('button', { name: 'Reading notes 2 entries' });
    fireEvent.click(toggle);
    const firstPage = await screen.findAllByRole('listitem');
    expect(firstPage.map((item) => item.querySelector('p')?.textContent)).toEqual([reading.entries[0].text]);
    fireEvent.click(screen.getByRole('button', { name: 'Load more (1 remaining)' }));
    await waitFor(() => expect(screen.getAllByRole('listitem').map((item) => item.querySelector('p')?.textContent))
      .toEqual(reading.entries.map((entry) => entry.text)));
    expect(read).toHaveBeenLastCalledWith('library/reading', '', 'cursor', expect.any(AbortSignal), 25);
    expect(screen.queryByRole('button', { name: /Load more/ })).toBeNull();

    fireEvent.click(toggle);
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    fireEvent.click(toggle);
    expect(toggle.getAttribute('aria-expanded')).toBe('true');
    expect(read).toHaveBeenCalledTimes(2);
    expect(screen.getAllByRole('listitem')).toHaveLength(2);
  });

  it('searches across topics, groups hits by topic and marks literal matches', async () => {
    const search = vi.spyOn(api, 'searchMemories').mockReset().mockResolvedValue({
      mode: 'hybrid',
      hits: [
        { ...reading.entries[0], score: 0.9 },
        { id: 'mem-craft', topic: 'crafts/materials', text: 'Matching craft note', revision: 1, score: 0.4 },
      ],
    });
    render(<TopicBrowser onRun={vi.fn()} initialTopics={topics} readTopics={vi.fn()} onClose={vi.fn()} />);
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: ' note ' } });
    await waitFor(() => expect(search).toHaveBeenCalledWith('note', '', expect.any(AbortSignal), 50));
    expect((await screen.findAllByRole('heading', { level: 3 })).map((item) => item.textContent)).toEqual(['Reading notes 1', 'Materials 1']);
    const items = screen.getAllByRole('listitem');
    expect(items).toHaveLength(2);
    // 归组后不再逐行重复主题名。
    expect(items[0].querySelector('small')).toBeNull();
    // 只有真正包含检索词的条目才高亮，且高亮的是原文中的字面片段。
    expect(items[0].querySelector('mark')).toBeNull();
    expect(items[1].querySelector('mark')?.textContent).toBe('note');
    expect(screen.getByText('2 results · Semantic search')).toBeTruthy();
  });

  it('filters the cards by topic and by category', () => {
    render(<TopicBrowser onRun={vi.fn()} initialTopics={topics} readTopics={vi.fn()} onClose={vi.fn()} />);
    const select = screen.getByRole('combobox', { name: 'Filter by topic' });
    fireEvent.change(select, { target: { value: 'crafts/materials' } });
    expect(screen.getAllByRole('button', { name: /Materials/ })).toHaveLength(1);
    expect(screen.queryByRole('button', { name: /Reading notes/ })).toBeNull();
    fireEvent.change(select, { target: { value: 'category:crafts' } });
    expect(screen.getAllByRole('button', { name: /Pattern reading/ })).toHaveLength(1);
    expect(screen.getAllByRole('button', { name: /Materials/ })).toHaveLength(1);
    expect(screen.queryByRole('button', { name: /Reading notes/ })).toBeNull();
  });

  it('opens the initial topic and loads its entries once', async () => {
    const read = vi.spyOn(api, 'memories').mockReset().mockResolvedValue(reading);
    const readTopics = vi.fn().mockResolvedValue(topics);
    render(<TopicBrowser onRun={vi.fn()} initialTopic="library/reading" readTopics={readTopics} onClose={vi.fn()} />);
    const items = await screen.findAllByRole('listitem');
    expect(items.map((item) => item.querySelector('p')?.textContent)).toEqual(reading.entries.map((entry) => entry.text));
    expect(read).toHaveBeenCalledOnce();
    // 单视图需要主题目录才能渲染卡片，因此目录会被读取。
    expect(readTopics).toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Reading notes 2 entries' }).getAttribute('aria-expanded')).toBe('true');
  });

  it('keeps a manual edit inline and only writes after confirmation', async () => {
    vi.spyOn(api, 'memories').mockReset().mockResolvedValue(reading);
    const edit = vi.spyOn(api, 'editMemory').mockResolvedValue({ id: reading.entries[0].id });
    render(<TopicBrowser onRun={vi.fn()} initialTopics={topics} initialTopic="library/reading"
      readTopics={vi.fn().mockResolvedValue(topics)} onClose={vi.fn()} />);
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

  it('guards dirty edits on tab switch and only closes the overlay when press and release both land on it', async () => {
    vi.spyOn(api, 'memories').mockReset().mockResolvedValue(reading);
    const onClose = vi.fn();
    render(<TopicBrowser onRun={vi.fn()} initialTopics={topics} initialTopic="library/reading"
      readTopics={vi.fn().mockResolvedValue(topics)} onClose={onClose} />);
    fireEvent.click((await screen.findAllByRole('button', { name: 'Edit' }))[0]);
    fireEvent.change(screen.getByLabelText('Memory text'), { target: { value: 'Unsaved edit' } });

    fireEvent.click(screen.getByRole('tab', { name: 'Profile' }));
    const guard = screen.getByRole('alertdialog', { name: 'Confirm discard changes' });
    expect(document.activeElement).toBe(within(guard).getByRole('button', { name: 'Back' }));
    expect(screen.getByLabelText<HTMLTextAreaElement>('Memory text').value).toBe('Unsaved edit');

    // 在面板内按下、拖到遮罩上松开不应关闭窗口。
    const overlay = screen.getByRole('dialog').parentElement as HTMLElement;
    fireEvent.mouseDown(screen.getByRole('dialog'));
    fireEvent.click(overlay);
    expect(onClose).not.toHaveBeenCalled();
    fireEvent.mouseDown(overlay);
    fireEvent.click(overlay);
    expect(screen.getByRole('alertdialog', { name: 'Confirm discard changes' })).toBeTruthy();
    fireEvent.click(within(screen.getByRole('alertdialog', { name: 'Confirm discard changes' }))
      .getByRole('button', { name: 'Discard changes' }));
    expect(onClose).toHaveBeenCalledOnce();
  });

  it('adds a memory from the top bar in a single save without extra confirmation', async () => {
    vi.spyOn(api, 'memories').mockReset().mockResolvedValue({ entries: [], next: null });
    const add = vi.spyOn(api, 'addMemory').mockResolvedValue({ id: 'synthetic' });
    render(<TopicBrowser onRun={vi.fn()} initialTopics={[]} readTopics={vi.fn().mockResolvedValue([])} onClose={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: 'Add memory' }));
    fireEvent.change(screen.getByLabelText('Topic'), { target: { value: 'notes' } });
    fireEvent.change(screen.getByLabelText('Memory text'), { target: { value: 'Synthetic memory' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(screen.queryByRole('group', { name: 'Confirm save' })).toBeNull();
    expect(await screen.findByText('Memory saved.')).toBeTruthy();
    expect(add).toHaveBeenCalledWith('notes', 'Synthetic memory', expect.stringMatching(/^[a-f0-9]{32}$/));
  });

  it('retries the topic list and a topic load in place and gives keyboard users a close control', async () => {
    const readTopics = vi.fn().mockRejectedValueOnce(new Error('Temporary outage.')).mockResolvedValueOnce(topics);
    const readTopic = vi.spyOn(api, 'memories').mockReset()
      .mockRejectedValueOnce(new Error('Try again.')).mockResolvedValueOnce(reading);
    const onClose = vi.fn();
    render(<TopicBrowser onRun={vi.fn()} readTopics={readTopics} onClose={onClose} />);
    expect(screen.getByRole('status').textContent).toBe('Loading topics…');
    expect((await screen.findByRole('alert')).textContent).toContain('Temporary outage.');
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(document.activeElement).toBe(screen.getByRole('dialog'));
    fireEvent.click(await screen.findByRole('button', { name: /Reading notes/ }));
    expect((await screen.findByRole('alert')).textContent).toContain('Try again.');
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByText(reading.entries[1].text)).toBeTruthy();
    expect(readTopic.mock.calls.map(([topic]) => topic)).toEqual([topics[0].topic, topics[0].topic]);
    fireEvent.click(screen.getByRole('button', { name: 'Close documents' }));
    expect(onClose).toHaveBeenCalledOnce();
  });

  it('keeps each expanded topic card on its own entries', async () => {
    const first = deferred<MemoryPage>();
    const second = deferred<MemoryPage>();
    vi.spyOn(api, 'memories').mockReset().mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    render(<TopicBrowser onRun={vi.fn()} initialTopics={topics} readTopics={vi.fn()} onClose={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: /Reading notes/ }));
    fireEvent.click(screen.getByRole('button', { name: /Pattern reading/ }));
    await act(async () => first.resolve(reading));
    await act(async () => second.resolve({ next: null, entries: [] }));
    expect(screen.getByText('No entries in this topic.')).toBeTruthy();
    // 后一个主题的空响应不会覆盖前一个主题已加载的条目。
    expect(screen.getAllByRole('listitem').map((item) => item.querySelector('p')?.textContent))
      .toEqual(reading.entries.map((entry) => entry.text));
  });

  it('keeps the cached list visible while refreshing, replaces it in place, and offers retry on failure', () => {
    const onRetryTopics = vi.fn();
    const { rerender } = render(
      <TopicBrowser onRun={vi.fn()} initialTopics={topics} loading readTopics={vi.fn()} onClose={vi.fn()} />,
    );
    expect(screen.getByText('Refreshing…')).toBeTruthy();
    rerender(
      <TopicBrowser onRun={vi.fn()} initialTopics={[...topics, { topic: 'crafts/foam', title: 'Foam', entries: 3 }]} readTopics={vi.fn()} onClose={vi.fn()} />,
    );
    expect(screen.getByRole('button', { name: 'Foam 3 entries' })).toBeTruthy();
    expect(screen.queryByText('Refreshing…')).toBeNull();
    rerender(
      <TopicBrowser onRun={vi.fn()} initialTopics={topics} loadError="Temporary outage." onRetryTopics={onRetryTopics} readTopics={vi.fn()} onClose={vi.fn()} />,
    );
    expect(screen.getByRole('button', { name: 'Materials 0 entries' })).toBeTruthy();
    expect(screen.getByRole('alert').textContent).toContain('Temporary outage.');
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(onRetryTopics).toHaveBeenCalledOnce();
  });

  it('shows only the retryable error when the first load fails with nothing cached', () => {
    const onRetryTopics = vi.fn();
    render(<TopicBrowser onRun={vi.fn()} loadError="Temporary outage." onRetryTopics={onRetryTopics} readTopics={vi.fn().mockResolvedValue([])} onClose={vi.fn()} />);
    expect(screen.getByRole('alert').textContent).toContain('Temporary outage.');
    expect(screen.queryByText('Loading topics…')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(onRetryTopics).toHaveBeenCalledOnce();
  });

  it('distinguishes an empty catalog from an unloaded catalog', () => {
    const readTopics = vi.fn();
    render(<TopicBrowser onRun={vi.fn()} initialTopics={[]} readTopics={readTopics} onClose={vi.fn()} />);
    expect(screen.getByText('No topics yet.')).toBeTruthy();
    expect(screen.queryByRole('searchbox')).toBeNull();
    expect(readTopics).not.toHaveBeenCalled();
  });

  it('edits topic title, empty category, description and merges topics after confirmation', async () => {
    const richTopics = [
      { topic: 'general/steam', title: 'Steam', description: '', entries: 1, updated: '2026-12-16' },
      { topic: 'entertainment/games', title: 'Games', description: 'Console & PC', entries: 10, updated: '2026-12-16' },
      { topic: 'health/body', title: 'Health', description: '', entries: 5, updated: '2026-12-16' },
    ];
    const updateTopic = vi.spyOn(api, 'updateTopic').mockReset().mockResolvedValue({
      topic: 'games', title: '游戏与娱乐', description: '游戏偏好与进度', entries: 10, updated: '2026-12-16',
    });
    const mergeTopic = vi.spyOn(api, 'mergeTopic').mockReset().mockResolvedValue({
      source: 'general/steam', target: 'entertainment/games', moved: 1,
    });
    const onClose = vi.fn();
    const readTopics = vi.fn().mockResolvedValue(richTopics);
    vi.spyOn(api, 'memories').mockReset().mockResolvedValue({ entries: [], next: null });

    render(<TopicBrowser onRun={vi.fn()} initialTopics={richTopics} readTopics={readTopics} onClose={onClose} />);
    expect(screen.getByText('Console & PC')).toBeTruthy();

    // 按 Escape 先关闭内联编辑器，不关闭整个 Documents 弹窗；且方向键不抢焦点。
    fireEvent.click(screen.getAllByRole('button', { name: 'Edit topic' })[0]);
    const desc = screen.getByLabelText<HTMLTextAreaElement>('Description');
    desc.focus();
    fireEvent.keyDown(desc, { key: 'ArrowDown' });
    expect(document.activeElement).toBe(desc);
    fireEvent.keyDown(desc, { key: 'Escape' });
    expect(screen.queryByRole('region', { name: 'Edit topic' })).toBeNull();
    expect(onClose).not.toHaveBeenCalled();

    // 编辑第二个 topic (Games)：改标题、清空分类、改描述
    fireEvent.click(screen.getAllByRole('button', { name: 'Edit topic' })[1]);
    fireEvent.change(screen.getByLabelText('Title'), { target: { value: '游戏与娱乐' } });
    fireEvent.change(screen.getByLabelText('Category (optional)'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('Description'), { target: { value: '游戏偏好与进度' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(updateTopic).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Confirm save' }));
    expect(await screen.findByText('Topic updated.')).toBeTruthy();
    expect(updateTopic).toHaveBeenCalledWith('entertainment/games', '游戏与娱乐', '游戏偏好与进度', '');

    // 合并第一个 topic (Steam)：合并下拉默认按条数降序，首项应为条目最多的 Games (10)
    fireEvent.click(screen.getAllByRole('button', { name: 'Edit topic' })[0]);
    const mergeTrigger = screen.getByRole('combobox', { name: 'Merge target' });
    expect(mergeTrigger.textContent).toContain('entertainment / Games (10)');
    fireEvent.click(mergeTrigger);
    const mergeList = await screen.findByRole('listbox', { name: 'Merge target' });
    fireEvent.keyDown(mergeList, { key: 'Tab' });
    expect(screen.queryByRole('listbox', { name: 'Merge target' })).toBeNull();
    expect(document.activeElement).not.toBe(mergeTrigger);
    fireEvent.click(screen.getByRole('button', { name: 'Merge topic' }));
    expect(mergeTopic).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Confirm merge' }));
    expect(await screen.findByText('Merged 1 memory.')).toBeTruthy();
    expect(mergeTopic).toHaveBeenCalledWith('general/steam', 'entertainment/games');
  });

  it('allows changing the topic when editing a memory', async () => {
    vi.spyOn(api, 'memories').mockReset().mockResolvedValue(reading);
    const edit = vi.spyOn(api, 'editMemory').mockReset().mockResolvedValue({ id: reading.entries[0].id });
    render(<TopicBrowser onRun={vi.fn()} initialTopics={topics} initialTopic="library/reading"
      readTopics={vi.fn().mockResolvedValue(topics)} onClose={vi.fn()} />);
    fireEvent.click((await screen.findAllByRole('button', { name: 'Edit' }))[0]);
    fireEvent.click(screen.getByRole('combobox', { name: 'Topic' }));
    const listbox = await screen.findByRole('listbox', { name: 'Topic' });
    fireEvent.click(within(listbox).getByRole('button', { name: /Materials/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm save' }));
    expect(await screen.findByText('Memory saved.')).toBeTruthy();
    expect(edit).toHaveBeenCalledWith(reading.entries[0].id, reading.entries[0].text, 1, 'crafts/materials');
  });

  it('exports markdown from the top bar and the profile tab', async () => {
    const exportDocs = vi.spyOn(api, 'exportDocumentsMarkdown').mockReset()
      .mockResolvedValueOnce('documents.md')
      .mockResolvedValueOnce('profile.md');
    vi.spyOn(api, 'memories').mockReset().mockResolvedValue(reading);
    vi.spyOn(api, 'runCommand').mockReset().mockResolvedValue({
      kind: 'result',
      title: 'Profile',
      message: 'Synthetic profile',
      reading: true,
    } as never);

    render(<TopicBrowser onRun={vi.fn()} initialTopics={topics} readTopics={vi.fn()} onClose={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: 'Export Markdown' }));
    expect(await screen.findByText('Exported documents.md')).toBeTruthy();
    expect(exportDocs).toHaveBeenNthCalledWith(1, 'all');

    fireEvent.click(screen.getByRole('tab', { name: 'Profile' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Export Markdown' }));
    expect(await screen.findByText('Exported profile.md')).toBeTruthy();
    expect(exportDocs).toHaveBeenNthCalledWith(2, 'profile');
  });

  it('edits and resets Soul inside Documents with two-step confirmation and token limit notice', async () => {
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

    render(<TopicBrowser onRun={vi.fn()} initialTopics={topics} readTopics={vi.fn()} onClose={vi.fn()} />);
    fireEvent.click(screen.getByRole('tab', { name: 'Soul' }));
    expect(readSoul).toHaveBeenCalledOnce();
    const editor = await screen.findByLabelText<HTMLTextAreaElement>('Soul content');
    expect(editor.value).toBe('你是研究助手。');
    expect(screen.getByText('7 / 2000 tokens')).toBeTruthy();
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Save' }).disabled).toBe(true);
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Revert' }).disabled).toBe(true);

    // 超过 2000 token 时给出截断提示。
    fireEvent.change(editor, { target: { value: '中'.repeat(2100) } });
    expect(screen.getByText(/Exceeds 2000 tokens/)).toBeTruthy();
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Revert' }).disabled).toBe(false);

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
    expect(await screen.findByText(/Soul saved/)).toBeTruthy();
    expect(saveSoul).toHaveBeenNthCalledWith(1, '你是克制的架构评审助手。');
    expect(screen.getByText('12 / 2000 tokens')).toBeTruthy();

    // 恢复默认人设同样需要二次确认。
    fireEvent.click(screen.getByRole('button', { name: 'Reset to default' }));
    expect(saveSoul).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: 'Confirm reset' }));
    expect(await screen.findByText(/Soul reset to default/)).toBeTruthy();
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

    render(<TopicBrowser onRun={vi.fn()} initialTopics={topics} readTopics={vi.fn()} onClose={vi.fn()} />);
    fireEvent.click(screen.getByRole('tab', { name: 'Soul' }));
    expect((await screen.findByRole('alert')).textContent).toContain('Disk unavailable.');
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    const editor = await screen.findByLabelText<HTMLTextAreaElement>('Soul content');
    expect(readSoul).toHaveBeenCalledTimes(2);
    expect(screen.getByText(/Empty content falls back/)).toBeTruthy();

    fireEvent.change(editor, { target: { value: 'Unsaved draft' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm save' }));
    expect((await screen.findByRole('alert')).textContent).toContain('Write failed.');
    expect(editor.value).toBe('Unsaved draft');
  });

  it('reloads the topic after a memory is deprecated', async () => {
    const read = vi.spyOn(api, 'memories').mockReset().mockResolvedValue(reading);
    const detail = {
      id: reading.entries[0].id, topic: 'library/reading', topic_title: 'Reading notes',
      text: reading.entries[0].text, revision: 1, status: 'active',
      timestamp: '2026-01-05T10:00:00+00:00', context: null, supersedes: null, source: null, versions: [], chain: [],
    };
    vi.spyOn(api, 'memoryDetail').mockReset().mockResolvedValue(detail);
    const deprecate = vi.spyOn(api, 'deprecateMemory').mockReset()
      .mockResolvedValue({ id: detail.id, revision: 2, status: 'deprecated' });
    render(<TopicBrowser onRun={vi.fn()} initialTopics={topics} initialTopic="library/reading"
      readTopics={vi.fn().mockResolvedValue(topics)} onClose={vi.fn()} />);
    fireEvent.click((await screen.findAllByRole('button', { name: 'Details' }))[0]);
    fireEvent.click(await screen.findByRole('button', { name: 'Deprecate' }));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm deprecate' }));
    expect(await screen.findByText('Memory deprecated.')).toBeTruthy();
    expect(deprecate).toHaveBeenCalledOnce();
    // 弃用后按需刷新该主题数据与条数。
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
  });

  it('drops a stale load-more page when the topic reloads after a deprecation', async () => {
    const stalePage = deferred<MemoryPage>();
    const firstEntry = reading.entries[0];
    const freshEntry = { ...reading.entries[1], id: 'mem-fresh', text: 'Fresh after deprecate' };
    const staleEntry = { ...reading.entries[0], id: 'mem-stale', text: 'Stale load more page' };
    const read = vi.spyOn(api, 'memories').mockReset()
      .mockResolvedValueOnce({ entries: [firstEntry], next: 'cursor' })
      .mockReturnValueOnce(stalePage.promise)
      .mockResolvedValue({ entries: [freshEntry], next: null });
    vi.spyOn(api, 'memoryDetail').mockReset().mockResolvedValue({
      id: firstEntry.id, topic: 'library/reading', topic_title: 'Reading notes',
      text: firstEntry.text, revision: 1, status: 'active',
      timestamp: '2026-01-05T10:00:00+00:00', context: null, supersedes: null,
      source: null, versions: [], chain: [],
    });
    vi.spyOn(api, 'deprecateMemory').mockReset()
      .mockResolvedValue({ id: firstEntry.id, revision: 2, status: 'deprecated' });
    render(<TopicBrowser onRun={vi.fn()} initialTopics={topics} initialTopic="library/reading"
      readTopics={vi.fn().mockResolvedValue(topics)} onClose={vi.fn()} />);
    fireEvent.click(await screen.findByRole('button', { name: /Load more/ }));
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
    fireEvent.click(screen.getAllByRole('button', { name: 'Details' })[0]);
    fireEvent.click(await screen.findByRole('button', { name: 'Deprecate' }));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm deprecate' }));
    expect(await screen.findByText('Fresh after deprecate')).toBeTruthy();
    await act(async () => { stalePage.resolve({ entries: [staleEntry], next: null }); });
    expect(screen.queryByText('Stale load more page')).toBeNull();
    expect(screen.getByText('Fresh after deprecate')).toBeTruthy();
  });

  it('keeps loaded entries when a load-more page fails and retries the same cursor', async () => {
    const first = reading.entries[0];
    const more = reading.entries[1];
    const read = vi.spyOn(api, 'memories').mockReset()
      .mockResolvedValueOnce({ entries: [first], next: 'cursor' })
      .mockRejectedValueOnce(new Error('Pagination failed.'))
      .mockResolvedValueOnce({ entries: [more], next: null });
    render(<TopicBrowser onRun={vi.fn()} initialTopics={topics} readTopics={vi.fn()} onClose={vi.fn()} />);
    const toggle = screen.getByRole('button', { name: 'Reading notes 2 entries' });
    fireEvent.click(toggle);
    await screen.findAllByRole('listitem');
    fireEvent.click(screen.getByRole('button', { name: 'Load more (1 remaining)' }));
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
    // 已加载条目不被替换，错误就地提示；重试沿用同一游标而非第一页。
    expect(screen.getAllByRole('listitem')).toHaveLength(1);
    expect(screen.getByRole('alert').textContent).toContain('Pagination failed.');
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(read).toHaveBeenNthCalledWith(3, 'library/reading', '', 'cursor', expect.any(AbortSignal), 25);
    await waitFor(() => expect(screen.getAllByRole('listitem')).toHaveLength(2));
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('resets editingId/adding on discard so Soul leave guard and topic editor return stay accurate', async () => {
    vi.spyOn(api, 'memories').mockReset().mockResolvedValue(reading);
    vi.spyOn(api, 'soul').mockReset().mockResolvedValue({
      text: 'Original soul',
      exists: true,
      default_text: 'Default soul',
      tokens: 3,
      max_tokens: 2000,
      truncated: false,
    });
    const onClose = vi.fn();
    render(
      <TopicBrowser
        onRun={vi.fn()}
        initialTopics={topics}
        initialTopic="library/reading"
        readTopics={vi.fn().mockResolvedValue(topics)}
        onClose={onClose}
      />,
    );

    // 1) 编辑记忆后切到 Soul 并确认放弃 -> editingId 必须清空，Soul 编辑后仍受防丢守卫保护。
    fireEvent.click((await screen.findAllByRole('button', { name: 'Edit' }))[0]);
    fireEvent.change(screen.getByLabelText('Memory text'), { target: { value: 'Unsaved memory' } });
    fireEvent.click(screen.getByRole('tab', { name: 'Soul' }));
    fireEvent.click(within(screen.getByRole('alertdialog', { name: 'Confirm discard changes' }))
      .getByRole('button', { name: 'Discard changes' }));

    const soulEditor = await screen.findByLabelText<HTMLTextAreaElement>('Soul content');
    fireEvent.change(soulEditor, { target: { value: 'Unsaved soul update' } });
    fireEvent.click(screen.getByRole('button', { name: 'Close documents' }));
    const soulGuard = screen.getByRole('alertdialog', { name: 'Confirm discard changes' });
    expect(onClose).not.toHaveBeenCalled();
    fireEvent.click(within(soulGuard).getByRole('button', { name: 'Back' }));

    // 切回 Topics 放弃 Soul 改动后，编辑记忆再点击编辑主题并放弃 -> 返回后搜索框不再被锁定。
    fireEvent.click(screen.getByRole('tab', { name: /Topics/ }));
    fireEvent.click(within(screen.getByRole('alertdialog', { name: 'Confirm discard changes' }))
      .getByRole('button', { name: 'Discard changes' }));
    fireEvent.click((await screen.findAllByRole('button', { name: 'Edit' }))[0]);
    fireEvent.change(screen.getByLabelText('Memory text'), { target: { value: 'Another unsaved edit' } });
    fireEvent.click(screen.getAllByRole('button', { name: 'Edit topic' })[0]);
    fireEvent.click(within(screen.getByRole('alertdialog', { name: 'Confirm discard changes' }))
      .getByRole('button', { name: 'Discard changes' }));
    fireEvent.click(screen.getByRole('button', { name: 'Back from edit topic' }));
    expect(screen.getByRole<HTMLInputElement>('searchbox').disabled).toBe(false);
  });

  it('guards leaving the Inferences tab while editing an inference and clears state after discard', async () => {
    vi.spyOn(api, 'inferencesPage').mockResolvedValue({
      items: [{
        id: 'inf-1',
        topic: 'general',
        text: 'Confirmed inference',
        status: 'confirmed',
        created_at: '2026-01-01T00:00:00Z',
        updated_at: '2026-01-01T00:00:00Z',
      }],
      total: 1,
      next: null,
      topics: [],
    });
    const onClose = vi.fn();
    render(
      <TopicBrowser
        onRun={vi.fn()}
        initialTopics={topics}
        initialView="inferences"
        readTopics={vi.fn().mockResolvedValue(topics)}
        onClose={onClose}
      />,
    );
    fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
    expect(screen.getByRole('textbox', { name: 'Edit inference' })).toBeTruthy();

    fireEvent.click(screen.getByRole('tab', { name: /Topics/ }));
    const guard = screen.getByRole('alertdialog', { name: 'Confirm discard changes' });
    fireEvent.click(within(guard).getByRole('button', { name: 'Discard changes' }));

    // 卸载 InferenceReview 后编辑态必须已清零，此时关闭窗口不再误弹窗。
    fireEvent.click(screen.getByRole('button', { name: 'Close documents' }));
    expect(onClose).toHaveBeenCalledOnce();
  });
});
