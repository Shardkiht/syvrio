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

  it('不把脚注引用与脚注定义拆散到两段', () => {
    const plain = para('前面没有引用的普通段落');
    const text = [
      plain,
      '',
      para('正文里引用了第一则脚注[^1]'),
      '',
      '[^1]: 脚注定义内容',
    ].join('\n');
    const parts = splitStreamingText(text);
    expect(parts).not.toBeNull();
    const [head, tail] = parts as [string, string];
    expect(head + tail).toBe(text);
    expect(head.trimEnd()).toBe(plain);
    expect(tail).toContain('[^1]');
    expect(tail).toContain('[^1]:');
  });

  it('不把引用式链接与链接定义拆散到两段', () => {
    const plain = para('前面没有链接的普通段落');
    const text = [
      plain,
      '',
      para('详见 [Syvrio][syvrio] 说明'),
      '',
      '[syvrio]: https://example.com/syvrio',
    ].join('\n');
    const parts = splitStreamingText(text);
    expect(parts).not.toBeNull();
    const [head, tail] = parts as [string, string];
    expect(head + tail).toBe(text);
    expect(head.trimEnd()).toBe(plain);
    expect(tail).toContain('[Syvrio][syvrio]');
    expect(tail).toContain('[syvrio]:');
  });

  it('不把脚注定义与其缩进续行拆散到两段', () => {
    const plain = para('前面没有引用的普通段落');
    const later = para('后面才出现的普通段落');
    const text = [
      plain,
      '',
      '[^1]: 定义首行',
      '  定义续行',
      '',
      later,
    ].join('\n');
    const parts = splitStreamingText(text);
    expect(parts).not.toBeNull();
    const [head, tail] = parts as [string, string];
    expect(head + tail).toBe(text);
    // 定义首行与缩进续行必须一起留在前缀，不能把续行推到尾部。
    expect(head).toContain('[^1]:');
    expect(head).toContain('定义续行');
    expect(tail.trimEnd()).toBe(later);
  });

  it('前缀里出现未定义的脚注引用时不在该边界拆分', () => {
    const plain = para('前面的普通段落');
    const text = [
      plain,
      '',
      para('正文里提前引用了[^9]'),
      '',
      para('后面才出现的其他段落'),
    ].join('\n');
    const parts = splitStreamingText(text);
    expect(parts).not.toBeNull();
    const [head, tail] = parts as [string, string];
    expect(head + tail).toBe(text);
    // 带未解析引用的段落连同后续段落一起留在尾部，前缀保持无引用的普通段落。
    expect(head.trimEnd()).toBe(plain);
    expect(tail).toContain('[^9]');
  });

  it('不把前缀链接定义与尾部引用拆散，并归一化标签大小写与空白', () => {
    const plain = para('前面的普通段落');
    const text = [
      plain,
      '',
      '[Syvrio   Docs]: https://example.com/docs',
      '',
      para('中间段落'),
      '',
      '详见 [使用手册][syvrio docs] 说明',
    ].join('\n');
    const parts = splitStreamingText(text);
    expect(parts).not.toBeNull();
    const [head, tail] = parts as [string, string];
    expect(head + tail).toBe(text);
    // 定义与尾部引用一起留在尾部，前缀只保留无关联的普通段落。
    expect(head.trimEnd()).toBe(plain);
    expect(tail).toContain('[Syvrio   Docs]:');
    expect(tail).toContain('[使用手册][syvrio docs]');
  });

  it('防范折叠引用与快捷引用依赖前缀定义（含顶层无前置安全段落返回 null）', () => {
    const collapsed = [
      '[Guide   Page]: https://example.com/guide',
      '',
      para('中间段落'),
      '',
      '参见 [guide page][]',
    ].join('\n');
    expect(splitStreamingText(collapsed)).toBeNull();

    const plain = para('独立前缀段落');
    const shortcut = [
      plain,
      '',
      '[Guide   Page]: https://example.com/guide',
      '',
      para('中间段落'),
      '',
      '直接参考 [GUIDE page] 即可',
    ].join('\n');
    const parts = splitStreamingText(shortcut);
    expect(parts).not.toBeNull();
    const [head, tail] = parts as [string, string];
    expect(head + tail).toBe(shortcut);
    expect(head.trimEnd()).toBe(plain);
    expect(tail).toContain('[Guide   Page]:');
    expect(tail).toContain('[GUIDE page]');
  });
});
