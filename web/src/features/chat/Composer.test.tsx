import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { testAttachmentPolicy } from '../../test/attachmentPolicy';
import { Composer } from './Composer';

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

