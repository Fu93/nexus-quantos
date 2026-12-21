import type { ReactNode } from 'react';

/** 卡片容器 */
export function Card({ title, children, style, className }: {
  title?: ReactNode;
  children: ReactNode;
  style?: React.CSSProperties;
  className?: string;
}) {
  return (
    <div className={`card${className ? ` ${className}` : ''}`} style={style}>
      {title && <div className="card-title">{title}</div>}
      {children}
    </div>
  );
}

/** 區塊標題列（可含 stale 狀態） */
export function SectionHead({ title, sub, right, stale }: {
  title: ReactNode;
  sub?: ReactNode;
  right?: ReactNode;
  stale?: boolean;
}) {
  return (
    <div className={`section-head${stale ? ' stale' : ''}`}>
      <div>
        <div className="section-title">{title}</div>
        {sub && <div className="section-sub">{sub}</div>}
      </div>
      {right && <div>{right}</div>}
    </div>
  );
}

/** KPI 大數字 + 差值 */
export function Kpi({ value, delta, deltaClass, note }: {
  value: ReactNode;
  delta?: ReactNode;
  deltaClass?: 'up' | 'down';
  note?: ReactNode;
}) {
  return (
    <>
      <div className="kpi-row">
        <span className="kpi-num">{value}</span>
        {delta && (
          <span className={`kpi-delta${deltaClass ? ` ${deltaClass}` : ''}`}>{delta}</span>
        )}
      </div>
      {note && <div className="kpi-note">{note}</div>}
    </>
  );
}

/** 摘要列（k / v） */
export function SummaryLine({ k, v, vClass }: { k: ReactNode; v: ReactNode; vClass?: string }) {
  // v 為空字串時顯示 skeleton bar（載入中狀態）
  const showSkel = typeof v === 'string' && v === '';
  return (
    <div className="summary-line">
      <span className="k">{k}</span>
      <span className="v" style={vClass ? { color: vClass } : undefined}>
        {showSkel ? <span className="skel-line skeleton mid" style={{ display: 'inline-block' }} /> : v}
      </span>
    </div>
  );
}
