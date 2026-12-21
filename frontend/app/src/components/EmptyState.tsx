import type { ReactNode } from 'react';

interface EmptyStateProps {
  /** 圖示（純文字或 SVG），預設空 */
  icon?: string;
  /** 標題文字 */
  title: string;
  /** 說明文字（選填） */
  description?: string;
  /** 額外操作按鈕（選填） */
  action?: ReactNode;
}

/**
 * 空狀態元件：用於資料為空時顯示友好引導。
 * 取代過去只有一行灰色文字的呈現。
 */
export default function EmptyState({ icon = '', title, description, action }: EmptyStateProps) {
  return (
    <div className="empty-state" role="status">
      {icon ? <div className="empty-icon mono" aria-hidden="true">{icon}</div> : null}
      <h3 className="empty-title">{title}</h3>
      {description && <p className="empty-desc">{description}</p>}
      {action && <div className="empty-action">{action}</div>}
    </div>
  );
}
