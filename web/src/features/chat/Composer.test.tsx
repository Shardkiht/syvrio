import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import { testAttachmentPolicy } from '../../test/attachmentPolicy';
import type { HealthResponse } from '../../types';
import { Composer, type ComposerDraft } from './Composer';
import { loadDrafts } from './drafts';

it('appends a restored undo draft after existing input instead of dropping it', () => {
  const onUndoDraftApplied = vi.fn();
  const { rerender } = render(<Composer busy={false} onSend={vi.fn()} onStop={vi.fn()} />);
  const input = screen.getByRole('textbox', { name: 'Message' }) as HTMLTextAreaElement;
  fireEvent.change(input, { target: { value: 'Current draft' } });
  rerender(<Composer busy={false} onSend={vi.fn()} onStop={vi.fn()}
    undoDraft="Undone question" onUndoDraftApplied={onUndoDraftApplied} />);
  expect(input.value).toBe('Current draft\n\nUndone question');
  expect(onUndoDraftApplied).toHaveBeenCalledOnce();
});

it('does not append blank lines when undoing an attachment-only message with empty text', () => {
  const onUndoDraftApplied = vi.fn();
  const { rerender } = render(<Composer busy={false} onSend={vi.fn()} onStop={vi.fn()} />);
  const input = screen.getByRole('textbox', { name: 'Message' }) as HTMLTextAreaElement;
  fireEvent.change(input, { target: { value: 'Current draft' } });
  rerender(<Composer busy={false} onSend={vi.fn()} onStop={vi.fn()}
    undoDraft="" onUndoDraftApplied={onUndoDraftApplied} />);
  expect(input.value).toBe('Current draft');
  expect(onUndoDraftApplied).toHaveBeenCalledOnce();
});

it('restores draft text from storage after a simulated reload', () => {
  sessionStorage.clear();
  const drafts = new Map<string | null, ComposerDraft>();
  const shared = { busy: false, onSend: vi.fn(), onStop: vi.fn() };
  vi.useFakeTimers();
  try {
    const view = render(<Composer {...shared} drafts={drafts} />);
    fireEvent.change(screen.getByRole('textbox', { name: 'Message' }), { target: { value: 'Saved draft' } });
    vi.advanceTimersByTime(300);
    view.unmount();
  } finally {
    vi.useRealTimers();
  }
  // 模拟刷新：重新从存储载入草稿后挂载输入框。
  render(<Composer {...shared} drafts={loadDrafts()} />);
  const input = screen.getByRole('textbox', { name: 'Message' }) as HTMLTextAreaElement;
  expect(input.value).toBe('Saved draft');
});

it('shows a dedicated stopping state and returns to an active stop on failure', () => {
  const props = { onSend: vi.fn(), onStop: vi.fn() };
  const { rerender } = render(<Composer {...props} busy stopping />);
  expect(screen.getByRole('button', { name: 'Stopping' }).hasAttribute('disabled')).toBe(true);
  // 取消请求失败后回到可点击的停止按钮，即重试入口。
  rerender(<Composer {...props} busy />);
  const stop = screen.getByRole('button', { name: 'Stop' });
  expect(stop.hasAttribute('disabled')).toBe(false);
  fireEvent.click(stop);
  expect(props.onStop).toHaveBeenCalledOnce();
});

it('uses the same primary button to send, stop, queue drafts while busy, and send again', () => {
  const props = { onSend: vi.fn(), onStop: vi.fn(), onInsert: vi.fn().mockResolvedValue(true) };
  const { rerender } = render(<Composer {...props} busy={false} />);
  const primary = screen.getByRole('button', { name: 'Send' });
  rerender(<Composer {...props} busy />);
  expect(screen.getByRole('button', { name: 'Stop' })).toBe(primary);
  expect(screen.queryByRole('button', { name: 'Queue message' })).toBeNull();
  expect(screen.queryByRole('button', { name: 'Insert' })).toBeNull();

  // 空草稿时点击主按钮停止当前回复。
  fireEvent.click(primary);
  expect(props.onStop).toHaveBeenCalledOnce();
  expect(props.onSend).not.toHaveBeenCalled();

  // 输入文字后主按钮切回纸飞机发送态，点击默认排入队列，不再显示独立 Queue / Insert 按钮。
  const input = screen.getByRole('textbox', { name: 'Message' });
  fireEvent.change(input, { target: { value: 'Next question' } });
  expect(screen.queryByRole('button', { name: 'Insert' })).toBeNull();
  expect(screen.getByRole('button', { name: 'Queue message' })).toBe(primary);
  fireEvent.click(primary);
  expect(props.onSend).toHaveBeenCalledWith('Next question');
  expect(props.onStop).toHaveBeenCalledOnce();
  // 发送入队清空草稿后，主按钮恢复为停止方块。
  expect(screen.getByRole('button', { name: 'Stop' })).toBe(primary);

  // 回复中输入命令时，主按钮同样切回发送态并执行命令，不渲染独立 Run 按钮。
  fireEvent.change(input, { target: { value: '/help' } });
  expect(screen.getByRole('button', { name: 'Run' })).toBe(primary);
  fireEvent.click(primary);
  expect(props.onSend).toHaveBeenCalledWith('/help');
  expect(screen.getByRole('button', { name: 'Stop' })).toBe(primary);

  // Ctrl+Enter 快捷键在回复中仍可触发插队。
  fireEvent.change(input, { target: { value: 'Urgent note' } });
  fireEvent.keyDown(input, { key: 'Enter', ctrlKey: true });
  expect(props.onInsert).toHaveBeenCalledWith('Urgent note');

  rerender(<Composer {...props} busy={false} />);
  expect(screen.getByRole('button', { name: 'Send' })).toBe(primary);
});

it('preserves unfinished input while the destination of a switch is unconfirmed', () => {
  const props = { busy: false, onSend: vi.fn(), onStop: vi.fn() };
  const { rerender } = render(<Composer {...props} checkingSelection />);
  const input = screen.getByRole('textbox', { name: 'Message' });
  fireEvent.change(input, { target: { value: 'still drafting' } });
  fireEvent.keyDown(input, { key: 'Enter' });
  fireEvent.click(screen.getByRole('button', { name: 'Send' }));
  expect(props.onSend).not.toHaveBeenCalled();
  expect((input as HTMLTextAreaElement).value).toBe('still drafting');
  rerender(<Composer {...props} />);
  fireEvent.keyDown(input, { key: 'Enter' });
  expect(props.onSend).toHaveBeenCalledWith('still drafting');
});

it('previews draft images locally and releases their URLs when removed or sent', async () => {
  const create = vi.fn((file: File) => 'blob:' + file.name);
  const revoke = vi.fn();
  class PreviewURL extends URL {
    static createObjectURL = create;
    static revokeObjectURL = revoke;
  }
  vi.stubGlobal('URL', PreviewURL);
  try {
    const onSend = vi.fn();
    render(<Composer attachmentPolicy={testAttachmentPolicy} busy={false} onSend={onSend} onStop={() => {}} />);
    const png = new File(['a'], 'one.png', { type: 'image/png' });
    const gif = new File(['b'], 'two.gif');
    const note = new File(['c'], 'notes.txt');
    fireEvent.change(screen.getByLabelText('Select attachments'), { target: { files: [png, gif, note] } });
    const thumb = await screen.findByRole('button', { name: 'Preview one.png' });
    expect(create).toHaveBeenCalledTimes(2);
    expect(screen.queryByText('one.png')).toBeNull();
    expect(screen.queryByText('two.gif')).toBeNull();
    expect(screen.getByTitle('notes.txt')).toBeTruthy();
    fireEvent.click(thumb);
    const dialog = screen.getByRole('dialog', { name: 'Preview one.png' });
    expect(dialog.querySelector('img')?.getAttribute('src')).toBe('blob:one.png');
    fireEvent.keyDown(dialog, { key: 'Escape' });
    expect(document.activeElement).toBe(thumb);
    expect(onSend).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Remove two.gif' }));
    expect(revoke).toHaveBeenCalledWith('blob:two.gif');
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    expect(onSend).toHaveBeenCalledWith('', [png, note]);
    expect(revoke).toHaveBeenCalledWith('blob:one.png');
  } finally {
    vi.unstubAllGlobals();
  }
});

it('pastes files and clipboard images into the draft and leaves plain text to the browser', async () => {
  const onSend = vi.fn();
  render(<Composer attachmentPolicy={testAttachmentPolicy} busy={false} onSend={onSend} onStop={() => {}} />);
  const input = screen.getByRole('textbox', { name: 'Message' });
  expect(fireEvent.paste(input, { clipboardData: { files: [], items: [{ kind: 'string' }] } })).toBe(true);
  const note = new File(['first'], 'report.txt');
  expect(fireEvent.paste(input, { clipboardData: { files: [note], items: [] } })).toBe(false);
  const renamed = new File(['first'], 'renamed.md');
  const changed = new File(['other'], 'report.txt');
  const image = new File(['image bytes'], 'screenshot', { type: 'image/png' });
  for (const file of [renamed, changed, image]) {
    fireEvent.paste(input, { clipboardData: { files: [], items: [{ kind: 'file', getAsFile: () => file }] } });
  }
  await screen.findByTitle('screenshot.png');
  expect(screen.getAllByRole('listitem')).toHaveLength(3);
  expect(screen.queryByTitle('renamed.md')).toBeNull();
  expect(onSend).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Send' }));
  const [, files] = onSend.mock.calls[0];
  expect(files.map((file: File) => file.name)).toEqual(['report.txt', 'report.txt', 'screenshot.png']);
});

it('uses the plus button to pick and send multiple attachments', async () => {
  const onSend = vi.fn();
  render(<Composer attachmentPolicy={testAttachmentPolicy} busy={false} onSend={onSend} onStop={() => {}} />);
  const picker = screen.getByLabelText('Select attachments') as HTMLInputElement;
  const openPicker = vi.spyOn(picker, 'click');
  fireEvent.click(screen.getByRole('button', { name: 'Attach files' }));
  expect(openPicker).toHaveBeenCalledOnce();
  expect(picker.multiple).toBe(true);
  const files = [new File(['a'], 'one.txt'), new File(['b'], 'two.md')];
  const extra = new File(['c'], 'meeting-notes-with-a-long-name.pdf');
  fireEvent.change(picker, { target: { files: [...files, new File(['a'], 'renamed.txt'), extra] } });
  await screen.findByRole('list', { name: 'Attachments' });
  fireEvent.click(screen.getByTitle(extra.name));
  expect(screen.getAllByRole('listitem')).toHaveLength(3);
  fireEvent.click(screen.getByRole('button', { name: `Remove ${extra.name}` }));
  expect(screen.getAllByRole('listitem')).toHaveLength(2);
  fireEvent.click(screen.getByRole('button', { name: 'Send' }));
  expect(onSend).toHaveBeenCalledWith('', files);
});

it('applies the backend policy to selection and keeps previous files on an invalid addition', async () => {
  const policy = { ...testAttachmentPolicy, extensions: ['.custom'], max_files: 2, max_file_bytes: 4, max_batch_bytes: 5 };
  const send = vi.fn();
  render(<Composer attachmentPolicy={policy} busy={false} onSend={send} onStop={() => {}} />);
  const picker = screen.getByLabelText('Select attachments') as HTMLInputElement;
  expect(picker.accept).toBe('.custom');
  const first = new File(['aa'], 'first.custom');
  const second = new File(['bbb'], 'second.custom');
  const pick = (...files: File[]) => fireEvent.change(picker, { target: { files } });
  pick(first);
  pick(new File(['aa'], 'copy.custom'), second);
  await screen.findByTitle(second.name);
  for (const [file, expected] of [
    [new File(['x'], 'wrong.txt'), /format/],
    [new File([], 'empty.custom'), /empty/i],
    [new File(['12345'], 'large.custom'), /at most/i],
    [new File(['c'], 'third.custom'), /at most 2/i],
  ] as const) {
    pick(file);
    expect((await screen.findByRole('alert')).textContent).toMatch(expected);
  }
  fireEvent.click(screen.getByRole('button', { name: 'Send' }));
  expect(send).toHaveBeenCalledWith('', [first, second]);
});

describe('Composer model and thinking controls', () => {
  const baseHealth: HealthResponse = {
    attachment_policy: testAttachmentPolicy,
    status: 'ok',
    version: '0.8.51',
    provider: 'openai',
    model: 'gpt-5',
    thinking_effort: 'medium',
    thinking_options: ['', 'low', 'medium', 'high'],
    busy: false,
    active_turn_id: null,
    static_ready: true,
  };

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('shows recent models grouped by provider and opens Settings via More models…', async () => {
    const searchModels = vi.spyOn(api, 'searchModels').mockResolvedValue({
      items: [
        { provider: 'openai', provider_label: 'OpenAI', model: 'gpt-5', label: 'openai/gpt-5', current: true, recent: true },
        { provider: 'deepseek', provider_label: 'DeepSeek', model: 'deepseek-chat', label: 'DeepSeek · deepseek-chat', current: false, recent: true },
        { provider: 'openai', provider_label: 'OpenAI', model: 'gpt-5-mini', label: 'OpenAI · gpt-5-mini', current: false, recent: true },
        { provider: 'openai', provider_label: 'OpenAI', model: 'gpt-4o', label: 'OpenAI · gpt-4o', current: false, recent: false },
      ],
      unavailable_providers: [],
    });
    const runCommand = vi.spyOn(api, 'runCommand').mockResolvedValue({
      status: 'ok',
      command: 'model',
      intent: 'model',
      message: 'Model switched: deepseek/deepseek-chat · applies next turn.',
      data: { model_changed: true },
      session_id: null,
      refresh_sessions: false,
      refresh_history: false,
    });
    const onSettingsChanged = vi.fn();
    const onOpenMoreModels = vi.fn();

    render(
      <Composer
        busy={false}
        health={baseHealth}
        onSend={vi.fn()}
        onStop={vi.fn()}
        onSettingsChanged={onSettingsChanged}
        onOpenMoreModels={onOpenMoreModels}
      />,
    );

    const modelBtn = screen.getByTestId('composer-model-trigger');
    expect(modelBtn.textContent).toBe('gpt-5');
    fireEvent.click(modelBtn);
    const menu = await screen.findByTestId('composer-model-menu');
    expect(searchModels).toHaveBeenCalledOnce();
    const groupLabels = Array.from(menu.querySelectorAll('.composer-model-group-label')).map((el) => el.textContent);
    expect(groupLabels).toEqual(['OpenAI', 'DeepSeek']);
    const openaiGroup = menu.querySelectorAll('.composer-model-group')[0];
    expect(Array.from(openaiGroup.querySelectorAll('button')).map((el) => el.textContent)).toEqual(['gpt-5', 'gpt-5-mini']);
    expect(menu.textContent).toContain('deepseek-chat');
    expect(menu.textContent).not.toContain('OpenAI ·');
    expect(menu.textContent).not.toContain('gpt-4o');
    expect(menu.querySelector('.composer-popover-check')).toBeNull();

    fireEvent.click(screen.getByRole('menuitemradio', { name: 'DeepSeek · deepseek-chat' }));
    await waitFor(() => expect(onSettingsChanged).toHaveBeenCalledOnce());
    expect(modelBtn.textContent).toBe('deepseek-chat');
    expect(screen.queryByRole('status')).toBeNull();
    expect(runCommand).toHaveBeenCalledWith({
      line: '/model deepseek/deepseek-chat',
      session_id: null,
      confirmed: false,
    });

    fireEvent.click(modelBtn);
    fireEvent.click(await screen.findByRole('menuitem', { name: 'More models…' }));
    expect(onOpenMoreModels).toHaveBeenCalledOnce();
    expect(screen.queryByTestId('composer-model-menu')).toBeNull();
  });

  it('switches reasoning effort immediately even while busy and keeps disabled chip when unsupported', async () => {
    const runCommand = vi.spyOn(api, 'runCommand').mockResolvedValue({
      status: 'ok',
      command: 'think',
      intent: 'think',
      message: 'Reasoning effort: high · applies next turn.',
      data: { model_changed: true },
      session_id: null,
      refresh_sessions: false,
      refresh_history: false,
    });
    const onSettingsChanged = vi.fn();

    const { rerender } = render(
      <Composer
        busy={true}
        health={baseHealth}
        onSend={vi.fn()}
        onStop={vi.fn()}
        onSettingsChanged={onSettingsChanged}
      />,
    );

    const thinkBtn = screen.getByTestId('composer-think-trigger') as HTMLButtonElement;
    expect(thinkBtn.disabled).toBe(false);
    expect(thinkBtn.textContent).toBe('Mid');

    fireEvent.click(thinkBtn);
    const menu = screen.getByTestId('composer-think-menu');
    expect(menu.querySelector('[aria-checked="true"]')?.textContent).toBe('Mid');
    fireEvent.click(screen.getByRole('menuitemradio', { name: 'High' }));
    await waitFor(() => expect(onSettingsChanged).toHaveBeenCalledOnce());
    expect(thinkBtn.textContent).toBe('High');
    expect(screen.queryByRole('status')).toBeNull();
    expect(runCommand).toHaveBeenCalledWith({
      line: '/think high',
      session_id: null,
      confirmed: false,
    });

    rerender(
      <Composer
        busy={false}
        health={{ ...baseHealth, model: 'plain-chat', thinking_effort: '', thinking_options: [] }}
        onSend={vi.fn()}
        onStop={vi.fn()}
      />,
    );
    expect(screen.queryByTestId('composer-think-trigger')).toBeNull();
  });

  it('retries recent model load errors in place and closes menus on Escape', async () => {
    const searchModels = vi.spyOn(api, 'searchModels')
      .mockRejectedValueOnce(new Error('Catalog offline.'))
      .mockResolvedValueOnce({
        items: [{ provider: 'openai', model: 'gpt-5', label: 'openai/gpt-5', current: true, recent: true }],
        unavailable_providers: [],
      });

    render(
      <Composer
        busy={false}
        health={baseHealth}
        onSend={vi.fn()}
        onStop={vi.fn()}
      />,
    );

    const modelBtn = screen.getByTestId('composer-model-trigger');
    fireEvent.click(modelBtn);
    expect((await screen.findByRole('alert')).textContent).toContain('Catalog offline.');
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByRole('menuitemradio', { name: 'openai/gpt-5' })).toBeTruthy();
    expect(searchModels).toHaveBeenCalledTimes(2);

    fireEvent.keyDown(screen.getByTestId('composer-model-menu'), { key: 'Escape' });
    expect(screen.queryByTestId('composer-model-menu')).toBeNull();
    expect(document.activeElement).toBe(modelBtn);
  });
});

describe('Composer stop entry on narrow screens', () => {
  function stubNarrow(matches: boolean) {
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: query === '(max-width: 767px)' ? matches : query === '(pointer: fine)',
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    }));
  }

  afterEach(() => vi.unstubAllGlobals());

  it('keeps a separate stop button beside the queue button while busy with a draft on narrow screens', () => {
    stubNarrow(true);
    const props = { onSend: vi.fn(), onStop: vi.fn() };
    render(<Composer {...props} busy />);
    const input = screen.getByRole('textbox', { name: 'Message' });
    fireEvent.change(input, { target: { value: 'Next question' } });
    const queue = screen.getByRole('button', { name: 'Queue message' });
    const stop = screen.getByRole('button', { name: 'Stop' });
    expect(stop).not.toBe(queue);
    fireEvent.click(stop);
    expect(props.onStop).toHaveBeenCalledOnce();
    expect(props.onSend).not.toHaveBeenCalled();
  });

  it('keeps the single primary queue button on wide screens while busy with a draft', () => {
    stubNarrow(false);
    const props = { onSend: vi.fn(), onStop: vi.fn() };
    render(<Composer {...props} busy />);
    const input = screen.getByRole('textbox', { name: 'Message' });
    fireEvent.change(input, { target: { value: 'Next question' } });
    expect(screen.getByRole('button', { name: 'Queue message' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Stop' })).toBeNull();
  });
});
