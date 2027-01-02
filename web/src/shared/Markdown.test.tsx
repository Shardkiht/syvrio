import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { Markdown } from './Markdown';

describe('Markdown', () => {

  it('still drops raw HTML instead of executing it', () => {
    const { container } = render(<Markdown text={'<img src=x onerror="alert(1)">'} />);
    // remark-gfm 未启用原始 HTML 解析，整个节点会被丢弃，
    // 其中的元素和事件处理器均无法进入 DOM。
    expect(container.querySelector('img')).toBeNull();
    expect(container.innerHTML).not.toContain('onerror');
  });

  it('opens http, https, and protocol-relative links in a new tab while keeping relative paths internal', () => {
    render(
      <Markdown text={'[HTTPS](https://example.com) [Proto](//cdn.example.com/a) [Internal](/docs)'} />,
    );
    const https = screen.getByRole('link', { name: 'HTTPS' });
    const proto = screen.getByRole('link', { name: 'Proto' });
    const internal = screen.getByRole('link', { name: 'Internal' });

    expect(https.getAttribute('target')).toBe('_blank');
    expect(https.getAttribute('rel')).toBe('noopener noreferrer');
    expect(proto.getAttribute('target')).toBe('_blank');
    expect(proto.getAttribute('rel')).toBe('noopener noreferrer');
    expect(internal.getAttribute('target')).toBeNull();
    expect(internal.getAttribute('rel')).toBeNull();
  });
});
