import { isValidElement, memo, createContext, useContext, useState, type ReactNode } from 'react';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import rehypeSanitize from 'rehype-sanitize';

import { ImagePreview } from '../features/chat/AttachmentImage';
import { tNow, useT } from './i18n';

const InsideLink = createContext(false);

const chatReferences: Components = {
  a({ href, title, children }) {
    const external = typeof href === 'string' && /^(?:https?:)?\/\//i.test(href);
    return (
      <InsideLink.Provider value={true}><a href={href} title={title}
        {...(external ? { target: '_blank', rel: 'noopener noreferrer' } : {})}>{children}</a></InsideLink.Provider>
    );
  },
  img: function MarkdownImage({ src, alt, title }) {
    const t = useT();
    const linked = useContext(InsideLink);
    return src ? <ImagePreview key={src} src={src} name={alt || t('Image')} title={title} linked={linked} />
      : <span>{alt || t('Image unavailable')}</span>;
  },
};

async function copyText(text: string): Promise<boolean> {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // 普通 HTTP 或受限 WebView 下回退到临时选区复制。
    }
  }
  try {
    const area = document.createElement('textarea');
    area.value = text;
    area.setAttribute('readonly', '');
    area.style.position = 'fixed';
    area.style.opacity = '0';
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(area);
    return ok;
  } catch {
    return false;
  }
}

const WRAPPED_CODE_LANGUAGES = new Set(['', 'text', 'txt', 'plaintext', 'plain', 'prompt', 'markdown', 'md']);

function extractCodeBlock(children: ReactNode): { language: string; content: string } | null {
  const child = Array.isArray(children) && children.length === 1 ? children[0] : children;
  if (!isValidElement<{ className?: string; children?: ReactNode }>(child) || child.type !== 'code') {
    return null;
  }
  const language = /language-([\w+-]+)/.exec(child.props.className || '')?.[1] || '';
  const raw = child.props.children;
  const text = typeof raw === 'string'
    ? raw
    : Array.isArray(raw)
      ? raw.map((part) => (typeof part === 'string' ? part : String(part ?? ''))).join('')
      : String(raw ?? '');
  return { language, content: text.replace(/\n$/, '') };
}

function CodeBlock({ language, content }: { language: string; content: string }) {
  const t = useT();
  const [status, setStatus] = useState<'idle' | 'copied' | 'failed'>('idle');
  const copy = async () => {
    const ok = await copyText(content);
    setStatus(ok ? 'copied' : 'failed');
    setTimeout(() => setStatus('idle'), 1500);
  };
  const label = status === 'copied' ? t('Copied') : status === 'failed' ? t('Copy failed') : t('Copy');
  const wrap = WRAPPED_CODE_LANGUAGES.has(language.toLowerCase());
  return (
    <div className={wrap ? 'code-block code-block-wrap' : 'code-block'}>
      <div className="code-head">
        <span>{language || 'text'}</span>
        <button type="button" onClick={() => void copy()} aria-label={status === 'copied' ? t('Copied code') : t('Copy code')}>
          {label}
        </button>
      </div>
      <pre><code>{content}</code></pre>
    </div>
  );
}

// 只读文档可以引用链接和图片，展示时避免跳转或加载资源。
const readingReferences: Components = {
  a({ href, children }) {
    return <span>{children}{href && children !== href && <span className="reading-reference"> ({href})</span>}</span>;
  },
  img({ src, alt }) {
    return <span>{alt || src || tNow('Image')}{alt && src && <span className="reading-reference"> ({src})</span>}</span>;
  },
};

const sharedTable: Components['table'] = ({ children }) => (
  <div className="table-wrap">
    <table>{children}</table>
  </div>
);

const chatComponents: Components = {
  ...chatReferences,
  // 覆写 pre 而不是 code，确保无语言单行代码块也走 CodeBlock，且避免 <pre><div class="code-block"> 嵌套。
  pre({ children }) {
    const block = extractCodeBlock(children);
    if (!block) return <pre>{children}</pre>;
    return <CodeBlock language={block.language} content={block.content} />;
  },
  table: sharedTable,
};

const readingComponents: Components = {
  ...readingReferences,
  table: sharedTable,
};

/** react-markdown 不渲染原始 HTML，rehype-sanitize 提供额外过滤。 */
export const MarkdownBody = memo(function MarkdownBody(
  { text, reading = false }: { text: string; reading?: boolean },
) {
  return (
    <ReactMarkdown
      remarkPlugins={[remarkGfm]}
      rehypePlugins={[rehypeSanitize]}
      components={reading ? readingComponents : chatComponents}
    >
      {text}
    </ReactMarkdown>
  );
});

export const Markdown = memo(function Markdown({ text, reading = false }: { text: string; reading?: boolean }) {
  return <div className="markdown"><MarkdownBody text={text} reading={reading} /></div>;
});
