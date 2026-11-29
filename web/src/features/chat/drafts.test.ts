import { beforeEach, expect, it, vi } from 'vitest';
import type { ComposerDraft } from './Composer';
import { flushDrafts, loadDrafts, persistDrafts, schedulePersist } from './drafts';

const draft = (text: string): ComposerDraft => ({ text, files: [] });

beforeEach(() => sessionStorage.clear());

it('restores saved drafts and maps the home view to the null key', () => {
  sessionStorage.setItem('syvrio.drafts.v1', JSON.stringify({ '': 'Hello', 's-1': 'Draft' }));
  const drafts = loadDrafts();
  expect(drafts.get(null)?.text).toBe('Hello');
  expect(drafts.get('s-1')?.text).toBe('Draft');
  expect(drafts.get('s-1')?.files).toEqual([]);
});

it('ignores damaged storage and invalid entries', () => {
  sessionStorage.setItem('syvrio.drafts.v1', 'not json');
  expect(loadDrafts().size).toBe(0);
  sessionStorage.setItem('syvrio.drafts.v1', JSON.stringify({ '': 42, 's-1': '', 's-2': 'Keep' }));
  const drafts = loadDrafts();
  expect(drafts.size).toBe(1);
  expect(drafts.get('s-2')?.text).toBe('Keep');
});

it('persists drafts and clears storage once every draft is gone', () => {
  const drafts = new Map<string | null, ComposerDraft>([['s-1', draft('Note')]]);
  persistDrafts(drafts);
  expect(sessionStorage.getItem('syvrio.drafts.v1')).toBe(JSON.stringify({ 's-1': 'Note' }));
  drafts.delete('s-1');
  persistDrafts(drafts);
  expect(sessionStorage.getItem('syvrio.drafts.v1')).toBeNull();
});

it('keeps in-memory drafts usable when storage rejects writes', () => {
  const write = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
    throw new DOMException('quota exceeded');
  });
  try {
    const drafts = new Map<string | null, ComposerDraft>([[null, draft('Home')]]);
    expect(() => persistDrafts(drafts)).not.toThrow();
    expect(drafts.get(null)?.text).toBe('Home');
  } finally {
    write.mockRestore();
  }
});

it('debounces scheduled writes and flushes the latest state immediately', () => {
  vi.useFakeTimers();
  try {
    const drafts = new Map<string | null, ComposerDraft>([['s-1', draft('First')]]);
    schedulePersist(drafts);
    drafts.set('s-1', draft('Second'));
    schedulePersist(drafts);
    vi.advanceTimersByTime(300);
    expect(sessionStorage.getItem('syvrio.drafts.v1')).toBe(JSON.stringify({ 's-1': 'Second' }));
    drafts.set('s-1', draft('Now'));
    flushDrafts(drafts);
    expect(sessionStorage.getItem('syvrio.drafts.v1')).toBe(JSON.stringify({ 's-1': 'Now' }));
  } finally {
    vi.useRealTimers();
  }
});
