import { useCallback, useEffect, useRef, useState } from 'react';
import { api, withStreamAuth } from '../api/client';
import { useLocale } from '../i18n/useLocale';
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
  const { t } = useLocale();
  const [logs, setLogs] = useState('Ready.\n');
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

  useEffect(() => {
    connectLogStream();
    return () => {
      if (esRef.current) {
        esRef.current.close();
        esRef.current = null;
      }
    };
  }, [connectLogStream]);

  useEffect(() => {
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [logs]);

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
          appendLog(t('任務已啟動，串流日誌...', 'Task started, streaming logs...'));
          connectLogStream();
        } else {
          appendLog(`Error: ${res?.message ?? t('未知錯誤', 'Unknown error')}`);
        }
      } catch (err) {
        appendLog(`Request failed: ${(err as Error).message}`);
      } finally {
        setBusy(false);
      }
    },
    [appendLog, connectLogStream, t],
  );

  const stopTask = useCallback(async () => {
    if (!running || busy) return;
    setBusy(true);
    try {
      appendLog(t('-> 送出停止指令...', '-> Sending stop signal...'));
      const res = await api.stopTask();
      appendLog(`-> ${res?.message ?? ''}`);
      const d = await api.taskStatus();
      if (d) setStatus(d);
    } catch (err) {
      appendLog(`${t('停止失敗', 'Stop failed')}: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  }, [running, busy, appendLog, t]);

  const progressText = status?.progress?.pct != null
    ? ` · ${t('進度', 'Progress')} ${Math.min(100, Number(status.progress.pct)).toFixed(1)}% (${status.progress.stage || ''})`
    : '';

  return (
    <div className="view">
      <SectionHead
        title={t('控制中心', 'Task Command Center')}
        sub={t('後端任務觸發與即時日誌', 'Backend pipeline triggers & real-time SSE log stream')}
      />

      <div className="card" style={{ marginBottom: 18 }}>
        <div style={{ marginBottom: 16, display: 'flex', flexWrap: 'wrap', gap: 8 }}>
          <button className="btn-primary" disabled={running || busy} onClick={() => trigger('data_chain')}>
            {t('同步官方每日資料鏈 (TWSE/TPEx/TAIFEX)', 'Sync Official Data Chain (TWSE/TPEx/TAIFEX)')}
          </button>
          <button className="btn-primary" disabled={running || busy} onClick={() => trigger('pipeline')}>
            {t('執行 Daily Pipeline (爬蟲與選股)', 'Run Daily Pipeline (Ingest & Screen)')}
          </button>
          <button className="btn-secondary" disabled={running || busy} onClick={() => trigger('fundamentals')}>
            {t('回填基本面 (ROE / F-Score)', 'Backfill Fundamentals (ROE / F-Score)')}
          </button>
          <button className="btn-secondary" disabled={running || busy} onClick={() => trigger('scan_macd')}>
            {t('掃描 MACD 關鍵K雷達', 'Scan MACD Key-Bar Radar')}
          </button>
          <button className="btn-secondary" disabled={running || busy} onClick={() => trigger('premarket')}>
            {t('執行 Premarket Brief (早報與微調)', 'Run Premarket Brief')}
          </button>
          <button className="btn-warning" disabled={running || busy} onClick={() => trigger('backfill')}>
            {t('偵測並補跑缺失資料 (Auto Backfill)', 'Auto Backfill Missing Bars')}
          </button>
          <button className="btn-accent" disabled={running || busy} onClick={() => trigger('weekend')}>
            {t('週末完整選股掃描 (Weekend Scan)', 'Run Weekend Full Scan')}
          </button>
          <button className="btn-danger" disabled={!running || busy} onClick={stopTask}>
            {t('停止任務', 'Stop Task')}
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
            ? `${status?.task_label ?? t('任務', 'Task')} ${t('執行中', 'running')} · ${t('已運行', 'Elapsed')} ${fmtDuration(status?.elapsed_sec)}` +
              ` · ${t('預估剩餘', 'ETA')} ${fmtDuration(status?.remaining_sec)} / ${fmtDuration(status?.expected_sec)}` +
              ` · ${t('硬性逾時', 'Timeout')} ${fmtDuration(status?.hard_timeout_sec)}` +
              progressText
            : t('目前無執行中的任務', 'No active background tasks')}
        </div>

        <div className="card-title">Live Terminal</div>
        <div className="terminal-box" ref={logRef}>
          {logs}
        </div>
      </div>
    </div>
  );
}
