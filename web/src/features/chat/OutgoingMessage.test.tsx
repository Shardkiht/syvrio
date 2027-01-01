import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { OutgoingMessage } from './OutgoingMessage';
import type { Delivery } from './useDeliveries';

const failed: Delivery = {
  id: 'a'.repeat(32),
  sessionId: 's-1',
  text: 'Failed message',
  attachments: [{ id: 'f-1', name: 'note.txt', media_type: 'text/plain' }],
  error: 'Network error',
};

describe('OutgoingMessage', () => {
  it('requires confirmation before discarding a failed message and its attachments, focusing Cancel', () => {
    const discard = vi.fn();
    render(<OutgoingMessage item={failed} retry={vi.fn().mockResolvedValue(undefined)} discard={discard} />);

    fireEvent.click(screen.getByRole('button', { name: 'Discard' }));
    expect(discard).not.toHaveBeenCalled();
    const first = screen.getByRole('alertdialog', { name: 'Confirm discard message' });
    expect(document.activeElement).toBe(within(first).getByRole('button', { name: 'Cancel' }));
    fireEvent.click(within(first).getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('alertdialog')).toBeNull();
    expect(discard).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Discard' }));
    const second = screen.getByRole('alertdialog', { name: 'Confirm discard message' });
    fireEvent.click(within(second).getByRole('button', { name: 'Discard' }));
    expect(discard).toHaveBeenCalledWith(failed.id);
  });
});
