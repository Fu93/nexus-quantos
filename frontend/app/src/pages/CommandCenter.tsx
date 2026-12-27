import { useCallback, useEffect, useRef, useState } from 'react';
import { useData } from '../store/DataProvider';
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
  const { data } = useData();
  const offline = data.health?.offline === true;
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
        {offline && <p className="inline-alert-row">{t('離線模式已停用資料更新與排程。請在另一個終端機執行匯入指令。', 'This server is offline. Run imports in a separate shell. Scheduled jobs are disabled.')}</p>}
        <div style={{ marginBottom: 14, display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
          <button type="button" className="btn-primary" disabled={offline || running || busy} onClick={() => trigger('pipeline')}>
            {t('執行 Daily Pipeline', 'Run Pipeline')}
          </button>
          <button type="button" className="btn-secondary" disabled={offline || running || busy} onClick={() => trigger('data_chain')}>
            {t('同步資料鏈', 'Sync Data Chain')}
          </button>
          <button type="button" className="btn-secondary" disabled={offline || running || busy} onClick={() => trigger('fundamentals')}>
            {t('回填基本面', 'Fundamentals')}
          </button>
          <button type="button" className="btn-secondary" disabled={offline || running || busy} onClick={() => trigger('scan_macd')}>
            {t('MACD 雷達', 'MACD Radar')}
          </button>
          <button type="button" className="btn-secondary" disabled={offline || running || busy} onClick={() => trigger('premarket')}>
            {t('盤前早報', 'Premarket')}
          </button>
          <button type="button" className="btn-secondary" disabled={offline || running || busy} onClick={() => trigger('backfill')}>
            {t('補跑缺失', 'Auto Backfill')}
          </button>
          <button type="button" className="btn-secondary" disabled={offline || running || busy} onClick={() => trigger('weekend')}>
            {t('週末掃描', 'Weekend Scan')}
          </button>
          <button type="button" className="btn-danger" style={{ marginLeft: 'auto' }} disabled={!running || busy} onClick={stopTask}>
            {t('停止任務', 'Stop Task')}
          </button>
        </div>

        <div
          className="task-status mono"
          style={{
            marginBottom: 12,
            fontSize: 12,
            color: running ? 'var(--sys-nominal)' : 'var(--text-dim)',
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
