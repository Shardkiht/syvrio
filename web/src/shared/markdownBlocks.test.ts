import { describe, expect, it } from 'vitest';

import { splitStreamingText } from './markdownBlocks';

// 默认重复次数保证单段远超 1200 字符的拆分阈值。
const para = (text: string, repeat = 200) => `${text} ${text.repeat(repeat)}`;

describe('splitStreamingText', () => {
  it('短文本不拆分', () => {
    expect(splitStreamingText('第一段。\n\n第二段。')).toBeNull();
  });

  it('单一长段落没有安全边界时不拆分', () => {
    expect(splitStreamingText(para('没有空行的连续段落。'))).toBeNull();
  });

  it('在最后一个块边界拆分，两段拼接还原原文', () => {
    const a = para('alpha');
    const b = para('beta');
    const c = '尾部正在生成的块';
    const text = `${a}\n\n${b}\n\n${c}`;
    const parts = splitStreamingText(text);
    expect(parts).not.toBeNull();
    const [head, tail] = parts as [string, string];
    expect(head + tail).toBe(text);
    expect(tail).toBe(c);
    expect(head.endsWith('\n\n')).toBe(true);
  });

  it('打开的代码围栏内不拆分，围栏闭合后取其后的边界', () => {
    const intro = para('intro');
    const text = [
      intro,
      '',
      '```python',
      para('print("x")', 60),
      '',
      para('仍在围栏里'),
      '```',
      '',
      para('fence 后的段落'),
    ].join('\n');
    const parts = splitStreamingText(text);
    expect(parts).not.toBeNull();
    const [head, tail] = parts as [string, string];
    expect(head + tail).toBe(text);
    expect(head).toContain('```python');
    expect(tail.startsWith('fence 后的段落')).toBe(true);
  });

  it('围栏未闭合时，围栏内部的空行边界不采用', () => {
    const text = ['```', para('code'), '', para('still fenced')].join('\n');
    expect(splitStreamingText(text)).toBeNull();
  });

  it('列表后空行再跟列表项会重排编号，不在此边界拆分', () => {
    const intro = para('intro');
    const text = [intro, '', para('1. 第一项'), '', '2. 第二项'].join('\n');
    const parts = splitStreamingText(text);
    expect(parts).not.toBeNull();
    const [head, tail] = parts as [string, string];
    expect(head + tail).toBe(text);
    // 前缀停在 intro 之后，列表整体留在尾部。
    expect(tail.includes('1. 第一项')).toBe(true);
    expect(head).toBe(`${intro}\n\n`);
  });

  it('列表后空行跟缩进续段不拆分', () => {
    const intro = para('intro');
    const text = [intro, '', para('- 第一项'), '', '  续段内容'].join('\n');
    const parts = splitStreamingText(text);
    expect(parts).not.toBeNull();
    const [, tail] = parts as [string, string];
    expect(tail.includes('- 第一项')).toBe(true);
  });

  it('列表结束后跟顶格段落可以拆分', () => {
    const list = para('- 项目一\n- 项目二', 120);
    const text = `${list}\n\n${para('列表后的普通段落')}`;
    const parts = splitStreamingText(text);
    expect(parts).not.toBeNull();
    const [head, tail] = parts as [string, string];
    expect(head + tail).toBe(text);
    expect(head).toContain('- 项目二');
  });
});
