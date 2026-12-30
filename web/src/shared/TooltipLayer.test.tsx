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

it('picks up updated title attributes and hides on pointerdown', () => {
  const { rerender } = render(<>
    <button type="button" title="Pending review"><span aria-hidden="true" /></button>
    <TooltipLayer />
  </>);
  const button = screen.getByRole('button');
  fireEvent.pointerOver(button);
  expect(screen.getByRole('tooltip').textContent).toBe('Pending review');
  expect(button.getAttribute('aria-label')).toBe('Pending review');

  fireEvent.pointerDown(button);
  expect(screen.queryByRole('tooltip')).toBeNull();

  rerender(<>
    <button type="button" title="Pending review (3)"><span aria-hidden="true" /></button>
    <TooltipLayer />
  </>);
  fireEvent.pointerOver(button);
  expect(screen.getByRole('tooltip').textContent).toBe('Pending review (3)');
  expect(button.getAttribute('aria-label')).toBe('Pending review (3)');
});

it('places the tooltip below the target when data-tooltip-placement="bottom" is set', () => {
  render(<>
    <time title="2026-12-07 17:46" data-tooltip-placement="bottom">12-07 17:46</time>
    <TooltipLayer />
  </>);
  const time = screen.getByText('12-07 17:46');
  time.getBoundingClientRect = () => ({
    top: 200, bottom: 220, left: 100, right: 180, width: 80, height: 20, x: 100, y: 200, toJSON: () => ({}),
  }) as DOMRect;
  fireEvent.pointerOver(time);
  const tip = screen.getByRole('tooltip');
  expect(tip.hasAttribute('data-above')).toBe(false);
  expect(tip.style.top).toBe('228px');
});

it('suppresses tooltip on pointer-driven or dialog-restored focus while preserving keyboard focus hints', () => {
  render(<>
    <button type="button" title="Dreaming..." />
    <TooltipLayer />
  </>);
  const button = screen.getByRole('button', { name: 'Dreaming...' });

  // 鼠标点击后触发 focusin 不弹出提示。
  fireEvent.pointerDown(button);
  fireEvent.focusIn(button);
  expect(screen.queryByRole('tooltip')).toBeNull();

  // 键盘切回后再聚焦，正常显示提示。
  fireEvent.keyDown(document, { key: 'Tab' });
  fireEvent.focusIn(button);
  expect(screen.getByRole('tooltip').textContent).toBe('Dreaming...');
  fireEvent.focusOut(button);

  // 关闭弹窗归还焦点（data-suppress-tooltip）即使此前按键操作过也不闪现提示。
  button.setAttribute('data-suppress-tooltip', '');
  fireEvent.focusIn(button);
  button.removeAttribute('data-suppress-tooltip');
  expect(screen.queryByRole('tooltip')).toBeNull();
});
