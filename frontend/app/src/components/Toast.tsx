import { createContext, useCallback, useContext, useRef, useState, type ReactNode } from 'react';
import { useLocale } from '../i18n/useLocale';

/** Toast 類型：success / error / info / warning */
export type ToastType = 'success' | 'error' | 'info' | 'warning';

interface ToastItem {
  id: number;
  type: ToastType;
  message: string;
}

interface ToastContextValue {
  show: (message: string, type?: ToastType) => void;
  success: (message: string) => void;
  error: (message: string) => void;
  info: (message: string) => void;
  warning: (message: string) => void;
}

const ToastContext = createContext<ToastContextValue>({
  show: () => {},
  success: () => {},
  error: () => {},
  info: () => {},
  warning: () => {},
});

export function useToast(): ToastContextValue {
  return useContext(ToastContext);
}

const TOAST_DURATION = 3000;

export function ToastProvider({ children }: { children: ReactNode }) {
  const { t } = useLocale();
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const idRef = useRef(0);

  const remove = useCallback((id: number) => {
    setToasts((prev) => prev.filter((item) => item.id !== id));
  }, []);

  const show = useCallback((message: string, type: ToastType = 'info') => {
    const id = ++idRef.current;
    setToasts((prev) => [...prev, { id, type, message }]);
    setTimeout(() => remove(id), TOAST_DURATION);
  }, [remove]);

  const value: ToastContextValue = {
    show,
    success: (m) => show(m, 'success'),
    error: (m) => show(m, 'error'),
    info: (m) => show(m, 'info'),
    warning: (m) => show(m, 'warning'),
  };

  return (
    <ToastContext.Provider value={value}>
      {children}
      <div className="toast-container" role="region" aria-label={t('通知', 'Notifications')}>
        {toasts.map((item) => (
          <div key={item.id} className={`toast toast-${item.type}`} role="alert">
            <span className="toast-icon" aria-hidden="true">
              {item.type === 'success' && '[OK]'}
              {item.type === 'error' && '[FAIL]'}
              {item.type === 'warning' && t('[警告]', '[WARN]')}
              {item.type === 'info' && t('[資訊]', '[INFO]')}
            </span>
            <span className="toast-msg">{item.message}</span>
            <button
              className="toast-close"
              onClick={() => remove(item.id)}
              aria-label={t('關閉通知', 'Dismiss notification')}
            >
              {t('關閉', 'Close')}
            </button>
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}
