import type { ReactNode } from 'react';

/**
 * 受限 Markdown 渲染：只支持模型实际会输出的最小子集
 * （标题、段落、列表、表格、行内加粗/代码、代码块）。
 * 不使用 dangerouslySetInnerHTML：所有文本都经 React 转义，模型无法注入 HTML/脚本。
 */

type Block =
  | { kind: 'paragraph'; text: string }
  | { kind: 'heading'; text: string }
  | { kind: 'list'; ordered: boolean; items: string[] }
  | { kind: 'table'; header: string[]; rows: string[][] }
  | { kind: 'code'; text: string };

const TABLE_SEPARATOR = /^\|[\s:|-]+\|$/;

function splitCells(line: string): string[] {
  const trimmed = line.trim().replace(/^\|/, '').replace(/\|$/, '');
  return trimmed.split('|').map((cell) => cell.trim());
}

/** 行内 **加粗** 与 `代码`；纯函数，便于单测与复用 */
export function renderInline(text: string, keyPrefix = 'inline'): ReactNode[] {
  const parts = text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g).filter((part) => part !== '');
  return parts.map((part, index) => {
    const key = `${keyPrefix}-${index}`;
    if (part.startsWith('**') && part.endsWith('**') && part.length > 4) {
      return (
        <strong key={key} className="font-semibold text-ink">
          {part.slice(2, -2)}
        </strong>
      );
    }
    if (part.startsWith('`') && part.endsWith('`') && part.length > 2) {
      return (
        <code key={key} className="rounded bg-surface-sunken px-1 py-0.5 text-caption text-accent-strong">
          {part.slice(1, -1)}
        </code>
      );
    }
    return <span key={key}>{part}</span>;
  });
}

export function parseBlocks(source: string): Block[] {
  const lines = source.replace(/\r\n/g, '\n').split('\n');
  const blocks: Block[] = [];
  let paragraph: string[] = [];

  const flushParagraph = () => {
    if (paragraph.length > 0) {
      blocks.push({ kind: 'paragraph', text: paragraph.join('\n') });
      paragraph = [];
    }
  };

  for (let index = 0; index < lines.length; index += 1) {
    const line = lines[index];
    const trimmed = line.trim();

    if (trimmed === '') {
      flushParagraph();
      continue;
    }

    if (trimmed.startsWith('```')) {
      flushParagraph();
      const codeLines: string[] = [];
      index += 1;
      while (index < lines.length && !lines[index].trim().startsWith('```')) {
        codeLines.push(lines[index]);
        index += 1;
      }
      blocks.push({ kind: 'code', text: codeLines.join('\n') });
      continue;
    }

    const heading = /^#{1,4}\s+(.*)$/.exec(trimmed);
    if (heading) {
      flushParagraph();
      blocks.push({ kind: 'heading', text: heading[1] });
      continue;
    }

    if (trimmed.startsWith('|') && index + 1 < lines.length && TABLE_SEPARATOR.test(lines[index + 1].trim())) {
      flushParagraph();
      const header = splitCells(trimmed);
      const rows: string[][] = [];
      index += 2;
      while (index < lines.length && lines[index].trim().startsWith('|')) {
        rows.push(splitCells(lines[index].trim()));
        index += 1;
      }
      index -= 1;
      blocks.push({ kind: 'table', header, rows });
      continue;
    }

    const listMatch = /^(?:(-|\*)|(\d+)\.)\s+(.*)$/.exec(trimmed);
    if (listMatch) {
      flushParagraph();
      const ordered = Boolean(listMatch[2]);
      const items: string[] = [listMatch[3]];
      while (index + 1 < lines.length) {
        const next = lines[index + 1].trim();
        const nextMatch = /^(?:(-|\*)|(\d+)\.)\s+(.*)$/.exec(next);
        if (!nextMatch || Boolean(nextMatch[2]) !== ordered) break;
        items.push(nextMatch[3]);
        index += 1;
      }
      blocks.push({ kind: 'list', ordered, items });
      continue;
    }

    paragraph.push(line);
  }

  flushParagraph();
  return blocks;
}

export interface AgentAnswerProps {
  content: string;
}

/** 助手回答：段落 + 列表 + 表格 + 行内强调，全部走 React 文本节点 */
export default function AgentAnswer({ content }: AgentAnswerProps) {
  const blocks = parseBlocks(content);
  return (
    <div className="space-y-2.5 text-body text-ink">
      {blocks.map((block, blockIndex) => {
        const key = `block-${blockIndex}`;
        if (block.kind === 'heading') {
          return (
            <h3 key={key} className="pt-1 text-subtitle font-medium text-ink">
              {renderInline(block.text, key)}
            </h3>
          );
        }
        if (block.kind === 'list') {
          const items = block.items.map((item, itemIndex) => (
            <li key={`${key}-${itemIndex}`} className="pl-1 marker:text-ink-muted">
              {renderInline(item, `${key}-${itemIndex}`)}
            </li>
          ));
          return block.ordered ? (
            <ol key={key} className="list-decimal space-y-1 pl-5">
              {items}
            </ol>
          ) : (
            <ul key={key} className="list-disc space-y-1 pl-5">
              {items}
            </ul>
          );
        }
        if (block.kind === 'table') {
          return (
            <div key={key} className="overflow-x-auto rounded-control border border-line">
              <table className="min-w-full border-collapse text-caption">
                <thead className="bg-surface-sunken text-ink-secondary">
                  <tr>
                    {block.header.map((cell, cellIndex) => (
                      <th key={`${key}-h-${cellIndex}`} className="whitespace-nowrap px-3 py-2 text-left font-medium">
                        {renderInline(cell, `${key}-h-${cellIndex}`)}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {block.rows.map((row, rowIndex) => (
                    <tr key={`${key}-r-${rowIndex}`} className="border-t border-line">
                      {row.map((cell, cellIndex) => (
                        <td key={`${key}-r-${rowIndex}-${cellIndex}`} className="whitespace-nowrap px-3 py-2 text-ink">
                          {renderInline(cell, `${key}-r-${rowIndex}-${cellIndex}`)}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          );
        }
        if (block.kind === 'code') {
          return (
            <pre key={key} className="overflow-x-auto rounded-control bg-surface-sunken p-3 text-caption text-ink-secondary">
              {block.text}
            </pre>
          );
        }
        return (
          <p key={key} className="whitespace-pre-wrap leading-relaxed">
            {renderInline(block.text, key)}
          </p>
        );
      })}
    </div>
  );
}
