import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { testAttachmentPolicy } from '../../test/attachmentPolicy';
import { Composer, type ComposerDraft } from './Composer';
import { loadDrafts } from './drafts';

function renderComposer() {
  return render(
    <Composer busy={false} progress="" onSend={() => {}} onStop={() => {}} />,
  );
}

it('restores draft text from storage after a simulated reload', () => {
  sessionStorage.clear();
  const drafts = new Map<string | null, ComposerDraft>();
  const shared = { busy: false, progress: '', onSend: vi.fn(), onStop: vi.fn() };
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
  const props = { progress: '', onSend: vi.fn(), onStop: vi.fn() };
  const { rerender } = render(<Composer {...props} busy stopping />);
  expect(screen.getByRole('button', { name: 'Stopping' }).hasAttribute('disabled')).toBe(true);
  // 取消请求失败后回到可点击的停止按钮，即重试入口。
  rerender(<Composer {...props} busy />);
  const stop = screen.getByRole('button', { name: 'Stop' });
  expect(stop.hasAttribute('disabled')).toBe(false);
  fireEvent.click(stop);
  expect(props.onStop).toHaveBeenCalledOnce();
});

it('replays the context ball rebound on activation and respects reduced motion', () => {
  renderComposer();
  const dial = screen.getByRole('button', { name: /Context estimate/ });
  const orb = dial.querySelector<HTMLElement>('.context-orb')!;
  const cancel = vi.fn();
  orb.animate = vi.fn().mockReturnValue({ cancel });
  const media = window.matchMedia('(prefers-reduced-motion: no-preference)');
  const preference = vi.spyOn(window, 'matchMedia').mockReturnValue({ ...media, matches: true });
  try {
    fireEvent.click(dial);
    expect(orb.animate).toHaveBeenCalledTimes(1);
    expect(dial.hasAttribute('aria-expanded')).toBe(false);
    fireEvent.pointerDown(dial);
    expect(cancel).toHaveBeenCalled();
    fireEvent.click(dial);
    expect(orb.animate).toHaveBeenCalledTimes(2);
    preference.mockReturnValue({ ...media, matches: false });
    fireEvent.click(dial);
    expect(orb.animate).toHaveBeenCalledTimes(2);
    expect(dial.hasAttribute('aria-expanded')).toBe(false);
  } finally {
    preference.mockRestore();
  }
});

it('uses the same primary button to send, stop, and send again', () => {
  const props = { progress: '', onSend: vi.fn(), onStop: vi.fn(), onInsert: vi.fn() };
  const { rerender } = render(<Composer {...props} busy={false} />);
  const primary = screen.getByRole('button', { name: 'Send' });
  rerender(<Composer {...props} busy />);
  expect(screen.getByRole('button', { name: 'Stop' })).toBe(primary);
  expect(screen.queryByRole('button', { name: 'Queue message' })).toBeNull();
  expect(screen.queryByRole('button', { name: 'Insert' })).toBeNull();

  const input = screen.getByRole('textbox', { name: 'Message' });
  fireEvent.change(input, { target: { value: 'Next question' } });
  expect(screen.getByRole('button', { name: 'Insert' })).toBeTruthy();
  fireEvent.click(primary);
  expect(props.onStop).toHaveBeenCalledOnce();
  expect(props.onSend).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Queue message' }));
  expect(props.onSend).toHaveBeenCalledWith('Next question');
  expect(screen.queryByRole('button', { name: 'Queue message' })).toBeNull();
  rerender(<Composer {...props} busy={false} />);
  expect(screen.getByRole('button', { name: 'Send' })).toBe(primary);
});

it('preserves unfinished input while the destination of a switch is unconfirmed', () => {
  const props = { busy: false, progress: '', onSend: vi.fn(), onStop: vi.fn() };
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
    render(<Composer attachmentPolicy={testAttachmentPolicy} busy={false} progress="" onSend={onSend} onStop={() => {}} />);
    const png = new File(['a'], 'one.png', { type: 'image/png' });
    const gif = new File(['b'], 'two.gif');
    const note = new File(['c'], 'notes.txt');
    fireEvent.change(screen.getByLabelText('Select attachments'), { target: { files: [png, gif, note] } });
    const thumb = await screen.findByRole('button', { name: 'Preview one.png' });
    expect(create).toHaveBeenCalledTimes(2);
    fireEvent.click(thumb);
    const dialog = screen.getByRole('dialog', { name: 'Preview one.png' });
    expect(dialog.querySelector('img')?.getAttribute('src')).toBe('blob:one.png');
    fireEvent.keyDown(dialog, { key: 'Escape' });
    expect(document.activeElement).toBe(thumb);
    expect(onSend).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Remove two.gif' }));
    expect(revoke).toHaveBeenCalledWith('blob:two.gif');
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    expect(onSend).toHaveBeenCalledWith('Analyze the attached files.', [png, note]);
    expect(revoke).toHaveBeenCalledWith('blob:one.png');
  } finally {
    vi.unstubAllGlobals();
  }
});

it('pastes files and clipboard images into the draft and leaves plain text to the browser', async () => {
  const onSend = vi.fn();
  render(<Composer attachmentPolicy={testAttachmentPolicy} busy={false} progress="" onSend={onSend} onStop={() => {}} />);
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
  render(<Composer attachmentPolicy={testAttachmentPolicy} busy={false} progress="" onSend={onSend} onStop={() => {}} />);
  const picker = screen.getByLabelText('Select attachments') as HTMLInputElement;
  const openPicker = vi.spyOn(picker, 'click');
  fireEvent.click(screen.getByRole('button', { name: 'Attach files' }));
  expect(openPicker).toHaveBeenCalledOnce();
  expect(picker.multiple).toBe(true);
  const files = [new File(['a'], 'one.txt'), new File(['b'], 'two.md')];
  const extra = new File(['c'], 'meeting-notes-with-a-long-name.pdf');
  fireEvent.change(picker, { target: { files: [...files, new File(['a'], 'renamed.txt'), extra] } });
  const attachments = await screen.findByRole('list', { name: 'Attachments' });
  const card = screen.getByRole('textbox', { name: 'Message' }).closest('.composer-card')!;
  expect(card.contains(attachments)).toBe(false);
  expect(attachments.compareDocumentPosition(card) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  fireEvent.click(screen.getByTitle(extra.name));
  expect(screen.getAllByRole('listitem')).toHaveLength(3);
  fireEvent.click(screen.getByRole('button', { name: `Remove ${extra.name}` }));
  expect(screen.getAllByRole('listitem')).toHaveLength(2);
  fireEvent.click(screen.getByRole('button', { name: 'Send' }));
  expect(onSend).toHaveBeenCalledWith('Analyze the attached files.', files);
});

/**
 * jsdom 没有布局引擎，测试直接指定输入框自适应高度所读取的尺寸。
 * offset 和 client 按实际输入框的 1 像素边框及 11 像素内边距模拟，
 * scroll 表示浏览器报告的内容高度。
 */
function measure(
  input: HTMLTextAreaElement,
  sizes: { scroll: number; offset: number; client: number },
) {
  Object.defineProperty(input, 'scrollHeight', { configurable: true, value: sizes.scroll });
  Object.defineProperty(input, 'offsetHeight', { configurable: true, value: sizes.offset });
  Object.defineProperty(input, 'clientHeight', { configurable: true, value: sizes.client });
}

describe('Composer sizing', () => {
  it('starts as a two-line box without a scrollbar', () => {
    renderComposer();
    const input = screen.getByTestId('composer-input') as HTMLTextAreaElement;
    expect(input.getAttribute('rows')).toBe('2');
    expect(input.style.overflowY).toBe('hidden');
    expect(input.style.height).toBe('');
  });

  it('grows with the content but keeps the scrollbar hidden below the cap', () => {
    renderComposer();
    const input = screen.getByTestId('composer-input') as HTMLTextAreaElement;
    measure(input, { scroll: 110, offset: 87, client: 85 });
    fireEvent.change(input, { target: { value: 'one\ntwo\nthree\nfour' } });
    expect(input.style.height).toBe('112px');
    expect(input.style.overflowY).toBe('hidden');
  });

  it('caps at the maximum height and only then scrolls', () => {
    renderComposer();
    const input = screen.getByTestId('composer-input') as HTMLTextAreaElement;
    measure(input, { scroll: 400, offset: 87, client: 85 });
    fireEvent.change(input, { target: { value: 'x\n'.repeat(20) } });
    expect(input.style.height).toBe('200px');
    expect(input.style.overflowY).toBe('auto');
  });

  it('returns to the two-line box after sending', () => {
    renderComposer();
    const input = screen.getByTestId('composer-input') as HTMLTextAreaElement;
    measure(input, { scroll: 110, offset: 87, client: 85 });
    fireEvent.change(input, { target: { value: 'one\ntwo\nthree\nfour' } });
    expect(input.style.height).toBe('112px');
    measure(input, { scroll: 85, offset: 87, client: 85 });
    fireEvent.change(input, { target: { value: '' } });
    expect(input.style.height).toBe('');
    expect(input.style.overflowY).toBe('hidden');
  });
});

it('applies the backend policy to selection and keeps previous files on an invalid addition', async () => {
  const policy = { ...testAttachmentPolicy, extensions: ['.custom'], max_files: 2, max_file_bytes: 4, max_batch_bytes: 5 };
  const send = vi.fn();
  render(<Composer attachmentPolicy={policy} busy={false} progress="" onSend={send} onStop={() => {}} />);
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
  expect(send).toHaveBeenCalledWith('Analyze the attached files.', [first, second]);
});
