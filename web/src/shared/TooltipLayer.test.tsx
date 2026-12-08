import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it } from 'vitest';
import { TooltipLayer } from './TooltipLayer';

it('replaces the native hint with one styled tooltip and keeps the accessible name', () => {
  render(<>
    <button type="button" title="Read documents"><span aria-hidden="true" /></button>
    <TooltipLayer />
  </>);
  const button = screen.getByRole('button');
  fireEvent.pointerOver(button);
  const tip = screen.getByRole('tooltip');
  expect(tip.textContent).toBe('Read documents');
  expect(button.hasAttribute('title')).toBe(false);
  expect(button.getAttribute('aria-describedby')).toBe(tip.id);
  // 图标按钮原本只有 title 提供名称，接管后补成 aria-label。
  expect(button.getAttribute('aria-label')).toBe('Read documents');

  fireEvent.keyDown(document, { key: 'Escape' });
  expect(screen.queryByRole('tooltip')).toBeNull();
  expect(button.hasAttribute('aria-describedby')).toBe(false);
});

it('keeps an existing accessible name and shows the hint on keyboard focus', () => {
  render(<>
    <button type="button" aria-label="Open settings" title="Settings (Alt+S)" />
    <TooltipLayer />
  </>);
  const button = screen.getByRole('button', { name: 'Open settings' });
  fireEvent.focusIn(button);
  expect(screen.getByRole('tooltip').textContent).toBe('Settings (Alt+S)');
  expect(button.getAttribute('aria-label')).toBe('Open settings');
  fireEvent.focusOut(button);
  expect(screen.queryByRole('tooltip')).toBeNull();
});

it('shows nothing for elements without a hint and hides the hint when the pointer leaves', () => {
  render(<>
    <button type="button">Plain</button>
    <button type="button" title="Scroll to bottom" />
    <TooltipLayer />
  </>);
  fireEvent.pointerOver(screen.getByRole('button', { name: 'Plain' }));
  expect(screen.queryByRole('tooltip')).toBeNull();
  const hinted = screen.getByRole('button', { name: 'Scroll to bottom' });
  fireEvent.pointerOver(hinted);
  expect(screen.getByRole('tooltip').textContent).toBe('Scroll to bottom');
  fireEvent.pointerOut(hinted);
  expect(screen.queryByRole('tooltip')).toBeNull();
});
