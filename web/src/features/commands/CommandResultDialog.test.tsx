import { render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { resultPanelFor } from './commands';
import type { CommandResponse } from '../../types';
import { CommandResultDialog } from './CommandUI';

function response(command: string, patch: Partial<CommandResponse> = {}): CommandResponse {
  return {
    command, intent: command, status: 'ok', message: '', data: null,
    session_id: null, refresh_history: false, refresh_sessions: false, ...patch,
  };
}

describe('command results', () => {

  it('reads the full article while keeping document links and images inert', () => {
    const panel = resultPanelFor(response('profile', {
      message: '## Reading\n\n- First point\n- Second point\n\n[Reference](https://example.invalid/ref)\n\n![Image](https://example.invalid/image.png)',
      data: { status: 'Generated profile', fact_count: 2, unique_count: 1 },
    }));
    const run = vi.fn();
    render(<CommandResultDialog panel={panel} title="" onRun={run} onClose={vi.fn()} />);
    const article = screen.getByRole('article');
    expect(within(article).getByRole('heading', { name: 'Reading' })).toBeTruthy();
    expect(within(article).getAllByRole('listitem')).toHaveLength(2);
    expect(article.querySelector('a, img, button')).toBeNull();
    expect(article.textContent).toContain('https://example.invalid/image.png');
    expect(screen.getByText('2 facts')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Run Dream' })).toBeTruthy();
    expect(run).not.toHaveBeenCalled();
  });

});
