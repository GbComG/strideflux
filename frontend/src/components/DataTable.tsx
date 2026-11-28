import type { ReactNode } from 'react';
import { useI18n } from '../i18n';

export interface DataTableColumn<T> {
  key: string;
  header: string;
  /** 单元格渲染：只做格式化，不做统计计算 */
  render?: (row: T) => ReactNode;
  align?: 'left' | 'right';
}

export interface DataTableProps<T> {
  columns: DataTableColumn<T>[];
  rows: T[];
  rowKey: (row: T) => string | number;
  loading?: boolean;
  /** 无数据时展示（传 EmptyState） */
  empty?: ReactNode;
  onRowClick?: (row: T) => void;
  /** 表格可访问名称 */
  caption?: string;
  /** 最小宽度（窄屏横向滚动而不是压缩字号） */
  minWidth?: number;
}

/** 统一表格：数据一律来自后端分页结果；暂无数据交由 empty 显式说明 */
export default function DataTable<T>({
  columns,
  rows,
  rowKey,
  loading = false,
  empty,
  onRowClick,
  caption,
  minWidth = 720,
}: DataTableProps<T>) {
  const { t } = useI18n();
  if (loading) {
    return (
      <div className="space-y-2 p-4" role="status" aria-label={t('common.loading')}>
        {Array.from({ length: 5 }).map((_, index) => (
          <div
            key={index}
            className="h-9 animate-pulse rounded-control bg-neutral-soft"
            style={{ animationDuration: '1.4s' }}
          />
        ))}
      </div>
    );
  }

  if (rows.length === 0) {
    return <div className="p-4">{empty}</div>;
  }

  return (
    <div className="overflow-x-auto">
      <table className="rd-table" style={{ minWidth }}>
        {caption ? <caption className="sr-only">{caption}</caption> : null}
        <thead>
          <tr>
            {columns.map((column) => (
              <th key={column.key} scope="col" className={column.align === 'right' ? 'text-right' : 'text-left'}>
                {column.header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr
              key={rowKey(row)}
              onClick={onRowClick ? () => onRowClick(row) : undefined}
              onKeyDown={
                onRowClick
                  ? (event) => {
                      if (event.key === 'Enter' || event.key === ' ') {
                        event.preventDefault();
                        onRowClick(row);
                      }
                    }
                  : undefined
              }
              tabIndex={onRowClick ? 0 : undefined}
              className={onRowClick ? 'cursor-pointer transition-colors hover:bg-surface-raised' : ''}
            >
              {columns.map((column) => (
                <td key={column.key} className={column.align === 'right' ? 'text-right tabular' : 'text-left'}>
                  {column.render ? column.render(row) : null}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
