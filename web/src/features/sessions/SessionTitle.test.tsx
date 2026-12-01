import { describe, expect, it } from 'vitest';
import type { SessionInfo } from '../../types';
import { sessionPreviewTitle } from './SessionTitle';

function session(title: string): SessionInfo {
  return {
    id: 's-1', title, messages: 1, started_at: '', updated_at: '', current: true,
  };
}

describe('sessionPreviewTitle', () => {
  it('uses the first user message while the conversation is unnamed', () => {
    expect(sessionPreviewTitle(session('未命名会话'), '0123456789abcdefghijkl'))
      .toBe('0123456789abcde');
  });

  it('prefers a saved title as soon as it arrives', () => {
    expect(sessionPreviewTitle(session('Generated title'), 'first question'))
      .toBe('Generated title');
  });

  it('keeps the unnamed placeholder when no message is available', () => {
    expect(sessionPreviewTitle(session('未命名会话'))).toBe('未命名会话');
  });
});
