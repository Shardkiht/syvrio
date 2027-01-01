import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ErrorBoundary } from './ErrorBoundary';

afterEach(() => { vi.restoreAllMocks(); });

function Boom({ broken }: { broken: boolean }) {
  if (broken) throw new Error('render exploded');
  return <p>panel body</p>;
}

describe('ErrorBoundary', () => {
  it('renders children while nothing throws', () => {
    render(<ErrorBoundary label="Settings"><Boom broken={false} /></ErrorBoundary>);
    expect(screen.getByText('panel body')).toBeTruthy();
  });

  it('keeps the rest of the interface alive and retries the failed region', () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    let broken = true;
    function Toggle() {
      return <Boom broken={broken} />;
    }
    render(
      <div>
        <p>chat stays</p>
        <ErrorBoundary label="Settings"><Toggle /></ErrorBoundary>
      </div>,
    );
    expect(screen.getByRole('alert').textContent).toContain('Settings could not be shown.');
    expect(screen.getByText('render exploded')).toBeTruthy();
    expect(screen.getByText('chat stays')).toBeTruthy();

    broken = false;
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(screen.getByText('panel body')).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('offers a page reload action alongside the local retry for stale chunks', () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    render(<ErrorBoundary label="Settings"><Boom broken /></ErrorBoundary>);
    expect(screen.getByRole('button', { name: 'Retry' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Reload page' })).toBeTruthy();
  });

  it('offers a dismiss action only when the host provides one', () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    const onDismiss = vi.fn();
    render(<ErrorBoundary onDismiss={onDismiss} dismissLabel="Reload"><Boom broken /></ErrorBoundary>);
    fireEvent.click(screen.getByRole('button', { name: 'Reload' }));
    expect(onDismiss).toHaveBeenCalledTimes(1);
  });
});
