/** 训练复盘等长文本的 Markdown 渲染（GFM 表格）。
 *
 * 用 react-markdown + remark-gfm：不注入原始 HTML（不做 dangerouslySetInnerHTML），
 * 表格宽时横向滚动，正文用正常无衬线字体，行高与段落间距适合长文阅读。
 */
import Markdown from 'react-markdown';
import remarkGfm from 'remark-gfm';

interface Props {
  text: string;
  /** 仍在流式输出时不做完整解析，避免闪烁 */
  streaming?: boolean;
}

const components = {
  h1: (props: React.HTMLAttributes<HTMLHeadingElement>) => (
    <h1 className="mt-4 mb-2 border-b border-line pb-1 text-title font-semibold text-ink" {...props} />
  ),
  h2: (props: React.HTMLAttributes<HTMLHeadingElement>) => (
    <h2 className="mt-4 mb-2 text-subtitle font-semibold text-ink" {...props} />
  ),
  h3: (props: React.HTMLAttributes<HTMLHeadingElement>) => (
    <h3 className="mt-3 mb-1.5 text-body font-semibold text-ink" {...props} />
  ),
  h4: (props: React.HTMLAttributes<HTMLHeadingElement>) => (
    <h4 className="mt-3 mb-1 text-body font-medium text-ink" {...props} />
  ),
  p: (props: React.HTMLAttributes<HTMLParagraphElement>) => (
    <p className="my-2 leading-7 text-body text-ink" {...props} />
  ),
  ul: (props: React.HTMLAttributes<HTMLUListElement>) => (
    <ul className="my-2 list-disc space-y-1 pl-5 text-body leading-7 text-ink" {...props} />
  ),
  ol: (props: React.HTMLAttributes<HTMLOListElement>) => (
    <ol className="my-2 list-decimal space-y-1 pl-5 text-body leading-7 text-ink" {...props} />
  ),
  li: (props: React.HTMLAttributes<HTMLLIElement>) => <li className="marker:text-ink-tertiary" {...props} />,
  blockquote: (props: React.HTMLAttributes<HTMLQuoteElement>) => (
    <blockquote className="my-3 border-l-2 border-accent/40 pl-3 text-body text-ink-secondary" {...props} />
  ),
  hr: () => <hr className="my-4 border-line" />,
  strong: (props: React.HTMLAttributes<HTMLElement>) => (
    <strong className="font-semibold text-ink" {...props} />
  ),
  em: (props: React.HTMLAttributes<HTMLElement>) => <em className="italic" {...props} />,
  a: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => (
    <a className="text-accent underline decoration-accent/40 underline-offset-2 hover:text-accent-strong"
      target="_blank" rel="noreferrer noopener" {...props} />
  ),
  code: ({ className, children, ...rest }: React.HTMLAttributes<HTMLElement>) => {
    const block = typeof className === 'string' && className.includes('language-');
    if (block) {
      return (
        <code className="block overflow-x-auto rounded-card bg-surface-sunken p-3 font-mono text-[12px] leading-6 text-ink"
          {...rest}>{children}</code>
      );
    }
    return (
      <code className="rounded bg-surface-sunken px-1 py-0.5 font-mono text-[12px] text-accent-strong"
        {...rest}>{children}</code>
    );
  },
  pre: (props: React.HTMLAttributes<HTMLPreElement>) => <pre className="my-3" {...props} />,
  table: (props: React.TableHTMLAttributes<HTMLTableElement>) => (
    <div className="my-3 overflow-x-auto">
      <table className="w-full border-collapse text-caption" {...props} />
    </div>
  ),
  thead: (props: React.HTMLAttributes<HTMLTableSectionElement>) => (
    <thead className="bg-surface-sunken text-ink" {...props} />
  ),
  th: (props: React.ThHTMLAttributes<HTMLTableCellElement>) => (
    <th className="border border-line px-2 py-1 text-left font-medium" {...props} />
  ),
  td: (props: React.TdHTMLAttributes<HTMLTableCellElement>) => (
    <td className="border border-line px-2 py-1 align-top text-ink-secondary" {...props} />
  ),
};

export default function MarkdownReport({ text, streaming = false }: Props) {
  return (
    <div className="max-w-none break-words">
      <Markdown remarkPlugins={[remarkGfm]} components={components} skipHtml>
        {text}
      </Markdown>
      {streaming && <span className="ml-0.5 inline-block h-4 w-1 animate-pulse bg-ink-tertiary align-middle" />}
    </div>
  );
}
