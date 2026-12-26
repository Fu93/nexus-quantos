import { useEffect, useState } from 'react';
import { AUTH_REQUIRED_EVENT, getApiToken, setApiToken } from '../api/client';
import { useData } from '../store/DataProvider';
import { useLocale } from '../i18n/useLocale';

/**
 * Bilingual 401 API Token Authentication Modal.
 * Automatically surfaces when the backend enforces QUANTOS_API_TOKEN and rejects
 * an unauthenticated / stale-token request with HTTP 401.
 */
export default function ApiTokenModal() {
  const { refresh } = useData();
  const { t } = useLocale();
  const [open, setOpen] = useState(false);
  const [tokenInput, setTokenInput] = useState('');
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    const onAuthRequired = () => {
      setTokenInput(getApiToken() || '');
      setOpen(true);
    };
    window.addEventListener(AUTH_REQUIRED_EVENT, onAuthRequired);
    return () => window.removeEventListener(AUTH_REQUIRED_EVENT, onAuthRequired);
  }, []);

  if (!open) return null;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleaned = tokenInput.trim();
    if (!cleaned) return;
    setSubmitting(true);
    try {
      setApiToken(cleaned);
      setOpen(false);
      await refresh();
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      style={{
        position: 'fixed',
        inset: 0,
        zIndex: 10000,
        background: 'rgba(4, 8, 16, 0.78)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: '1rem',
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="quantos-auth-title"
        style={{
          background: 'var(--bg-raised)',
          border: '1px solid var(--amber-terminal)',
          borderRadius: 8,
          padding: '1.5rem',
          maxWidth: 440,
          width: '100%',
          boxShadow: '0 20px 35px rgba(0, 0, 0, 0.55)',
        }}
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
          <h3 id="quantos-auth-title" style={{ margin: 0, fontSize: '1.05rem', color: 'var(--text-bright)' }}>
            {t('API Token 認證 (401 Unauthorized)', 'API Token Authentication (401)')}
          </h3>
          <button
            type="button"
            onClick={() => setOpen(false)}
            aria-label={t('關閉', 'Close')}
            style={{ background: 'none', border: 'none', color: 'var(--text-dim)', cursor: 'pointer', fontSize: 16 }}
          >
            x
          </button>
        </div>

        <p style={{ fontSize: 13, color: 'var(--text-mid)', lineHeight: 1.6, marginBottom: 14 }}>
          {t(
            '後端服務已啟用 QUANTOS_API_TOKEN 防護。請輸入有效權杖，系統將寫入本機瀏覽器並透過 X-API-Token 標頭重新載入戰情室資料。',
            'This server enforces QUANTOS_API_TOKEN authentication. Enter your token to store it locally and authenticate requests via the X-API-Token header.',
          )}
        </p>

        <form onSubmit={handleSubmit} style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <input
            type="password"
            value={tokenInput}
            onChange={(e) => setTokenInput(e.target.value)}
            placeholder={t('輸入 QUANTOS_API_TOKEN...', 'Enter QUANTOS_API_TOKEN...')}
            aria-label="QUANTOS_API_TOKEN"
            autoFocus
            style={{
              width: '100%',
              padding: '9px 12px',
              borderRadius: 5,
              border: '1px solid var(--line)',
              background: 'var(--bg-panel)',
              color: 'var(--text-bright)',
              fontFamily: 'var(--mono)',
              fontSize: 13,
            }}
          />
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => setOpen(false)}
              disabled={submitting}
            >
              {t('稍後再說', 'Dismiss')}
            </button>
            <button
              type="submit"
              className="btn-primary"
              disabled={submitting || !tokenInput.trim()}
            >
              {submitting ? t('驗證中...', 'Authenticating...') : t('儲存並重新載入', 'Save & Reload')}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
