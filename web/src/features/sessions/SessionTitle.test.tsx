import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { SessionInfo } from '../../types';
import { tNow } from '../../shared/i18n';
import {
  BACKEND_UNTITLED_SESSION, SessionTitle, UNTITLED_SESSION, isUntitledTitle,
  sessionPreviewTitle, useSessionTitleEdits,
} from './SessionTitle';

function session(title: string): SessionInfo {
  return {
    id: 's-1', title, messages: 1, started_at: '', updated_at: '', current: true,
  };
}

function renderTitle(title: string, rename: (id: string, title: string) => Promise<void>) {
  function Wrapper() {
    const editor = useSessionTitleEdits(rename);
    return <SessionTitle session={session(title)} editor={editor} />;
  }
  return render(<Wrapper />);
}

describe('sessionPreviewTitle', () => {
  it('uses the first user message while the conversation is unnamed', () => {
    expect(sessionPreviewTitle(session(UNTITLED_SESSION), '0123456789abcdefghijkl'))
      .toBe('0123456789abcde');
  });

  it('prefers a saved title as soon as it arrives', () => {
    expect(sessionPreviewTitle(session('Generated title'), 'first question'))
      .toBe('Generated title');
  });

  it('keeps the unnamed placeholder when no message is available', () => {
    expect(sessionPreviewTitle(session(UNTITLED_SESSION))).toBe(tNow('Untitled conversation'));
  });

  it('treats an empty title as unnamed', () => {
    expect(sessionPreviewTitle(session(''), 'first question')).toBe('first question');
    expect(sessionPreviewTitle(session(''))).toBe(tNow('Untitled conversation'));
  });

  it('treats the backend default title as unnamed', () => {
    expect(isUntitledTitle(BACKEND_UNTITLED_SESSION)).toBe(true);
    expect(sessionPreviewTitle(session(BACKEND_UNTITLED_SESSION), '0123456789abcdefghijkl'))
      .toBe('0123456789abcde');
    expect(sessionPreviewTitle(session(BACKEND_UNTITLED_SESSION))).toBe(tNow('Untitled conversation'));
  });

  it('counts preview characters instead of UTF-16 units', () => {
    expect(sessionPreviewTitle(session(UNTITLED_SESSION), '😀'.repeat(16)))
      .toBe('😀'.repeat(15));
  });
});

describe('SessionTitle editing', () => {
  it('opens a confirm popover on Enter and cancels without saving', async () => {
    const rename = vi.fn();
    renderTitle('Earlier chat', rename);
    const input = screen.getByRole<HTMLInputElement>('textbox', { name: 'Conversation title' });
    fireEvent.change(input, { target: { value: 'New title' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    const dialog = await screen.findByRole('alertdialog', { name: 'Rename session' });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(rename).not.toHaveBeenCalled();
    expect(input.value).toBe('Earlier chat');
  });

  it('saves after confirming the title change', async () => {
    const rename = vi.fn().mockResolvedValue(undefined);
    renderTitle('Earlier chat', rename);
    const input = screen.getByRole<HTMLInputElement>('textbox', { name: 'Conversation title' });
    fireEvent.change(input, { target: { value: 'New title' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    const dialog = await screen.findByRole('alertdialog', { name: 'Rename session' });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(rename).toHaveBeenCalledWith('s-1', 'New title'));
  });

  it('discards the draft and blurs the input on Escape or unchanged Enter', () => {
    const rename = vi.fn();
    renderTitle('Earlier chat', rename);
    const input = screen.getByRole<HTMLInputElement>('textbox', { name: 'Conversation title' });
    input.focus();
    expect(document.activeElement).toBe(input);
    fireEvent.change(input, { target: { value: 'Discarded' } });
    fireEvent.keyDown(input, { key: 'Escape' });
    expect(rename).not.toHaveBeenCalled();
    expect(input.value).toBe('Earlier chat');
    expect(document.activeElement).not.toBe(input);

    input.focus();
    expect(document.activeElement).toBe(input);
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(rename).not.toHaveBeenCalled();
    expect(document.activeElement).not.toBe(input);
  });

  it('shows the localized untitled placeholder', () => {
    renderTitle('', vi.fn());
    expect(screen.getByRole<HTMLInputElement>('textbox', { name: 'Conversation title' }).value).toBe('Untitled conversation');
  });
});
