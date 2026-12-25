import { useCallback, useEffect, useRef, useState } from 'react';
import { api, withStreamAuth } from '../api/client';
import { SectionHead } from '../components/primitives';
import type { TaskStatusData } from '../api/types';

function fmtDuration(totalSec?: number): string {
  if (totalSec == null) return '00:00:00';
  const s = Math.max(0, Math.floor(totalSec));
  const h = String(Math.floor(s / 3600)).padStart(2, '0');
  const m = String(Math.floor((s % 3600) / 60)).padStart(2, '0');
  const sec = String(s % 60).padStart(2, '0');
  return `${h}:${m}:${sec}`;
}

export default function CommandCenter() {
  const [logs, setLogs] = useState('等待執行...\n');
  const [status, setStatus] = useState<TaskStatusData | null>(null);
  const [busy, setBusy] = useState(false);
  const logRef = useRef<HTMLDivElement>(null);
  const esRef = useRef<EventSource | null>(null);

  const appendLog = useCallback((text: string) => {
    setLogs((prev) => {
      const combined = `${prev}${text}\n`;
      const lines = combined.split('\n');
      return lines.length > 600 ? lines.slice(-600).join('\n') : combined;
    });
  }, []);

  const connectLogStream = useCallback(() => {
    if (esRef.current) {
      esRef.current.close();
      esRef.current = null;
    }
    const es = new EventSource(withStreamAuth('/api/stream/logs'));
    esRef.current = es;
    es.onmessage = (e) => {
      if (e.data === '--- No active task logs ---') {
        setLogs((prev) => (prev === 'Connecting to log stream...\n' ? 'Ready.\n' : prev));
        return;
      }
      setLogs((prev) => {
        const combined = `${prev}${e.data}\n`;
        const lines = combined.split('\n');
        return lines.length > 600 ? lines.slice(-600).join('\n') : combined;
      });
    };
    es.onerror = () => {
      es.close();
      if (esRef.current === es) esRef.current = null;
    };
  }, []);

  // 初次掛載連線 SSE 日誌串流
  useEffect(() => {
    connectLogStream();
    return () => {
      if (esRef.current) {
        esRef.current.close();
        esRef.current = null;
      }
    };
  }, [connectLogStream]);

  // 自動捲動到底部
  useEffect(() => {
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [logs]);

  // 任務狀態輪詢（每秒）
  useEffect(() => {
    const poll = async () => {
      const d = await api.taskStatus();
      if (d) setStatus(d);
    };
    poll();
    const timer = setInterval(poll, 1000);
    return () => clearInterval(timer);
  }, []);

  const running = status?.running ?? false;

  const trigger = useCallback(
    async (kind: 'pipeline' | 'premarket' | 'backfill' | 'weekend' | 'data_chain' | 'fundamentals' | 'scan_macd') => {
      setBusy(true);
      try {
        setLogs('Starting task...\n');
        const res = await api.trigger(kind);
        if (res?.status === 'success') {
          appendLog('任務已啟動，串流日誌...');
          connectLogStream();
        } else {
          appendLog(`Error: ${res?.message ?? '未知錯誤'}`);
        }
      } catch (err) {
        appendLog(`Request failed: ${(err as Error).message}`);
      } finally {
        setBusy(false);
      }
    },
    [appendLog],
  );

  const stopTask = useCallback(async () => {
    if (!running || busy) return;
    setBusy(true);
    try {
      appendLog('→ 送出停止指令...');
      const res = await api.stopTask();
      appendLog(`→ ${res?.message ?? ''}`);
      const d = await api.taskStatus();
      if (d) setStatus(d);
    } catch (err) {
      appendLog(`停止失敗: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  }, [running, busy, appendLog]);

  const progressText = status?.progress?.pct != null
    ? ` · 進度 ${Math.min(100, Number(status.progress.pct)).toFixed(1)}% (${status.progress.stage || ''})`
    : '';

  return (
    <div className="view">
      <SectionHead title="控制中心" sub="後端任務觸發與即時日誌" />

      <div className="card" style={{ marginBottom: 18 }}>
        <div style={{ marginBottom: 16, display: 'flex', flexWrap: 'wrap', gap: 8 }}>
          <button className="btn-primary" disabled={running || busy} onClick={() => trigger('data_chain')}>
            同步官方每日資料鏈 (TWSE/TPEx/TAIFEX)
          </button>
          <button className="btn-primary" disabled={running || busy} onClick={() => trigger('pipeline')}>
            執行 Daily Pipeline (爬蟲與選股)
          </button>
          <button className="btn-secondary" disabled={running || busy} onClick={() => trigger('fundamentals')}>
            回填基本面 (ROE / F-Score)
          </button>
          <button className="btn-secondary" disabled={running || busy} onClick={() => trigger('scan_macd')}>
            掃描 MACD 關鍵K雷達
          </button>
          <button className="btn-secondary" disabled={running || busy} onClick={() => trigger('premarket')}>
            執行 Premarket Brief (早報與微調)
          </button>
          <button className="btn-warning" disabled={running || busy} onClick={() => trigger('backfill')}>
            偵測並補跑缺失資料 (Auto Backfill)
          </button>
          <button className="btn-accent" disabled={running || busy} onClick={() => trigger('weekend')}>
            週末完整選股掃描 (Weekend Scan)
          </button>
          <button className="btn-danger" disabled={!running || busy} onClick={stopTask}>
            停止任務
          </button>
        </div>

        <div
          className="task-status"
          style={{
            marginBottom: 12,
            fontSize: 12,
            color: running ? 'var(--gain)' : 'var(--text-mid)',
          }}
        >
          {running
            ? `${status?.task_label ?? '任務'} 執行中 · 已運行 ${fmtDuration(status?.elapsed_sec)}` +
              ` · 預估剩餘 ${fmtDuration(status?.remaining_sec)} / 上限 ${fmtDuration(status?.expected_sec)}` +
              ` · 硬性逾時 ${fmtDuration(status?.hard_timeout_sec)}` +
              progressText
            : '目前無執行中的任務'}
        </div>

        <div className="card-title">Live Terminal</div>
        <div className="terminal-box" ref={logRef}>
          {logs}
        </div>
      </div>
    </div>
  );
}
