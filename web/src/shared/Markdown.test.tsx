import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { Markdown } from './Markdown';

const TABLE = [
  '| 字段 | 值 | 说明 |',
  '| --- | --- | --- |',
  '| USER_STATUS | 1 | 正常 |',
  '| XT36 | 在矫 | 矫正状态 |',
].join('\n');

describe('Markdown', () => {
  it('renders GFM tables with header and body cells', () => {
    const { container } = render(<Markdown text={TABLE} />);
    const table = container.querySelector('.table-wrap > table');
    expect(table).not.toBeNull();
    expect(container.querySelectorAll('thead th')).toHaveLength(3);
    expect(container.querySelectorAll('tbody tr')).toHaveLength(2);
    expect(screen.getByText('USER_STATUS')).toBeTruthy();
    expect(screen.getByText('在矫')).toBeTruthy();
    // 表格源码中的竖线不能作为普通文本残留。
    expect(container.textContent).not.toContain('| --- |');
  });

  it('keeps tables inside a horizontally scrollable wrapper', () => {
    const { container } = render(<Markdown text={TABLE} />);
    const wrap = container.querySelector('.table-wrap');
    expect(wrap?.tagName).toBe('DIV');
    // 表格始终包在滚动容器中，不能直接挂在 .markdown 下。
    expect(container.querySelector('.markdown > table')).toBeNull();
  });

  it('renders tables mixed with paragraphs and code', () => {
    const text = ['说明如下：', '', TABLE, '', '结束。'].join('\n');
    const { container } = render(<Markdown text={text} />);
    expect(container.querySelectorAll('p')).toHaveLength(2);
    expect(container.querySelector('.table-wrap')).not.toBeNull();
  });

  it('supports other GFM marks such as strikethrough', () => {
    const { container } = render(<Markdown text="旧值 ~~已废弃~~ 新值" />);
    expect(container.querySelector('del')?.textContent).toBe('已废弃');
  });

  it('uses the chat thumbnail and viewer for Markdown images, including updates during a reply', () => {
    const { rerender } = render(<Markdown text="![Architecture](/diagram.png)" />);
    const thumb = screen.getByRole('button', { name: 'Preview Architecture' });
    fireEvent.click(thumb);
    rerender(<Markdown text={'![Architecture](/diagram.png)\n\nMore text'} />);
    expect(screen.getByRole('img', { name: 'Architecture' }).getAttribute('src')).toBe('/diagram.png');
    fireEvent.click(screen.getByRole('button', { name: 'Actual size' }));
    expect(screen.getByRole('region', { name: 'Scrollable image' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Fit to screen' }));
    expect(screen.queryByRole('region', { name: 'Scrollable image' })).toBeNull();
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
    expect(document.activeElement).toBe(thumb);
  });

  it('keeps linked images navigable and read-only documents free of image requests', () => {
    const text = '[![Diagram](/diagram.png)](/guide)';
    const { rerender, container } = render(<Markdown text={text} />);
    const link = screen.getByRole('link', { name: 'Diagram' });
    expect(link.getAttribute('href')).toBe('/guide');
    expect(link.querySelector('.message-image img')).toBeTruthy();
    expect(link.querySelector('button')).toBeNull();
    rerender(<Markdown text={text} reading />);
    expect(container.querySelector('img')).toBeNull();
  });

  it('still drops raw HTML instead of executing it', () => {
    const { container } = render(<Markdown text={'<img src=x onerror="alert(1)">'} />);
    // remark-gfm 未启用原始 HTML 解析，整个节点会被丢弃，
    // 其中的元素和事件处理器均无法进入 DOM。
    expect(container.querySelector('img')).toBeNull();
    expect(container.innerHTML).not.toContain('onerror');
  });

  it('renders single-line unlabelled and indented code blocks as wrapped CodeBlock cards without outer pre nesting', () => {
    const fenced = '```\nPull each item aside cleanly in a single very long line.\n```';
    const { container, rerender } = render(<Markdown text={fenced} />);
    const block = container.querySelector('.code-block');
    expect(block).not.toBeNull();
    expect(block?.classList.contains('code-block-wrap')).toBe(true);
    expect(block?.parentElement?.tagName).not.toBe('PRE');
    expect(screen.getByRole('button', { name: 'Copy code' })).toBeTruthy();

    rerender(<Markdown text={'    indented single line prompt without fence'} />);
    const indented = container.querySelector('.code-block');
    expect(indented).not.toBeNull();
    expect(indented?.classList.contains('code-block-wrap')).toBe(true);
    expect(indented?.parentElement?.tagName).not.toBe('PRE');
  });

  it('keeps source code blocks scrollable, wraps text/prompt/markdown blocks, and leaves inline code and reading mode intact', () => {
    const text = [
      'Inline `code()` here.',
      '',
      '```python',
      'print("hello")',
      '```',
      '',
      '```prompt',
      'A very long prompt line.',
      '```',
      '',
      '```markdown',
      'A very long markdown prompt line.',
      '```',
    ].join('\n');
    const { container, rerender } = render(<Markdown text={text} />);
    expect(container.querySelector('p > code')?.textContent).toBe('code()');
    const blocks = container.querySelectorAll('.code-block');
    expect(blocks).toHaveLength(3);
    expect(blocks[0].classList.contains('code-block-wrap')).toBe(false);
    expect(blocks[1].classList.contains('code-block-wrap')).toBe(true);
    expect(blocks[2].classList.contains('code-block-wrap')).toBe(true);

    rerender(<Markdown text={'```\nread-only block\n```'} reading />);
    expect(container.querySelector('.code-block')).toBeNull();
    expect(container.querySelector('.markdown > pre > code')?.textContent).toBe('read-only block\n');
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
