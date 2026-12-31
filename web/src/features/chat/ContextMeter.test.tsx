import { render, screen } from '@testing-library/react';
import { expect, it } from 'vitest';
import type { ContextUsage } from '../../types';
import { ContextMeter } from './ContextMeter';

function estimate(session: string | null, used: number): ContextUsage {
  return { session_id: session, used, limit: 1000, compact_threshold: 0.85 };
}

it('warns at the server trigger and falls back to the ratio for older servers', () => {
  const usage = estimate('a', 699);
  const meter = (value: ContextUsage) => <ContextMeter usage={value} compaction={null} />;
  const warning = () => screen.queryByText('Near the compaction threshold');
  const { rerender } = render(meter({ ...usage, compaction_trigger_tokens: 700 }));
  expect(warning()).toBeNull();
  rerender(meter({ ...usage, used: 700, compaction_trigger_tokens: 700 }));
  expect(warning()).toBeTruthy();
  rerender(meter({ ...usage, used: 849 }));
  expect(warning()).toBeNull();
  rerender(meter({ ...usage, used: 850 }));
  expect(warning()).toBeTruthy();
});

it('shows exact usage and clears a failed estimate', () => {
  const { rerender } = render(<ContextMeter usage={estimate('a', 140)} compaction={null} />);
  const dial = screen.getByRole('button', { name: /140.*14%/ });
  expect(dial.textContent).toBe('14%');
  rerender(<ContextMeter usage={estimate('a', 8)} compaction={null} />);
  expect(dial.getAttribute('aria-label')).toContain('(<1%)');
  rerender(<ContextMeter usage={null} compaction={null} />);
  expect(dial.textContent).toBe('—');
  expect(dial.getAttribute('aria-label')).toContain('Estimate unavailable');
});
