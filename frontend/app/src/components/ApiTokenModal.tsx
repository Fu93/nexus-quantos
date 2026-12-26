import { useEffect, useState } from 'react';
import { AUTH_REQUIRED_EVENT, getApiToken, setApiToken } from '../api/client';
import { useData } from '../store/DataProvider';
import { useLocale } from '../i18n/useLocale';
import { IconClose } from './Icons';

/**
 * Bilingual 401 API Token Authentication Modal.
 * Styled with Stripe Dashboard x Apple HIG surface hierarchy.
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

  useEffect(() => {
    if (!open) return;
    const onEsc = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false);
    };
    window.addEventListener('keydown', onEsc);
    return () => window.removeEventListener('keydown', onEsc);
  }, [open]);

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
        background: 'rgba(9, 13, 22, 0.56)',
        backdropFilter: 'blur(6px)',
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
          border: '1px solid var(--line-strong)',
          borderRadius: 'var(--radius-xl)',
          padding: '24px',
          maxWidth: 440,
          width: '100%',
          boxShadow: 'var(--shadow-float)',
        }}
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
          <h2 id="quantos-auth-title" style={{ margin: 0, fontSize: '16px', fontWeight: 650, color: 'var(--text-bright)' }}>
            {t('API Token 認證 (401 Unauthorized)', 'API Token Authentication (401)')}
          </h2>
          <button
            type="button"
            onClick={() => setOpen(false)}
            aria-label={t('關閉', 'Close')}
            className="icon-btn"
            style={{ height: 28, minWidth: 28, padding: 0 }}
          >
            <IconClose size={14} />
          </button>
        </div>

        <p style={{ fontSize: 13, color: 'var(--text-mid)', lineHeight: 1.6, marginBottom: 16 }}>
          {t(
            '後端服務已啟用 QUANTOS_API_TOKEN 防護。請輸入有效權杖，系統將寫入本機瀏覽器並透過 X-API-Token 標頭重新載入戰情室資料。',
            'This server enforces QUANTOS_API_TOKEN authentication. Enter your token to store it locally and authenticate requests via the X-API-Token header.',
          )}
        </p>

        <form onSubmit={handleSubmit} style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            <label htmlFor="quantos-api-token-input" style={{ fontSize: 12, fontWeight: 600, color: 'var(--text-mid)' }}>
              QUANTOS_API_TOKEN
            </label>
            <input
              id="quantos-api-token-input"
              type="password"
              value={tokenInput}
              onChange={(e) => setTokenInput(e.target.value)}
              placeholder={t('輸入有效 API Token...', 'Paste your API token...')}
              autoFocus
              style={{
                width: '100%',
                padding: '9px 12px',
                fontFamily: 'var(--mono)',
                fontSize: 13,
              }}
            />
          </div>
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
            <button
              type="button"
              className="btn-secondary"
              style={{ marginRight: 0 }}
              onClick={() => setOpen(false)}
              disabled={submitting}
            >
              {t('稍後再說', 'Dismiss')}
            </button>
            <button
              type="submit"
              className="btn-primary"
              style={{ marginRight: 0 }}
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
