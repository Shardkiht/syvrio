import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { FailedEdit } from './editRecovery';
import { RecoveredEdit } from './MessageActions';

const edit: FailedEdit = {
  sessionId: 's',
  messageId: 'm1',
  mode: 'retry',
  draft: { text: 'recoverable note', attachments: [] },
  error: '',
};

function renderRecovered(writeText: ReturnType<typeof vi.fn>) {
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: { writeText },
  });
  return render(
    <RecoveredEdit edit={edit} busy={false} onChange={vi.fn()} onRetry={vi.fn()} onDiscard={vi.fn()} />,
  );
}

afterEach(() => {
  delete (navigator as unknown as Record<string, unknown>).clipboard;
});

describe('RecoveredEdit copy feedback', () => {
  it('shows the copied state after the draft text copies successfully', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    renderRecovered(writeText);
    fireEvent.click(screen.getByRole('button', { name: 'Copy text' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Copied' })).toBeTruthy());
    expect(writeText).toHaveBeenCalledWith('recoverable note');
  });

  it('gives a visible and announced failure feedback when the copy is rejected', async () => {
    const writeText = vi.fn().mockRejectedValue(new Error('Write denied.'));
    renderRecovered(writeText);
    fireEvent.click(screen.getByRole('button', { name: 'Copy text' }));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toBe('Copy failed'));
    expect(screen.getByRole('button', { name: 'Copy failed' })).toBeTruthy();
  });
});
