import { Component, type ErrorInfo, type ReactNode } from 'react';

interface Props {
  children: ReactNode;
  fallback?: ReactNode;
}

interface State {
  hasError: boolean;
  error: Error | null;
}

/**
 * 全域錯誤邊界：攔截子元件 render/lifecycle 拋出的錯誤，
 * 顯示友好的錯誤頁面 + 重試按鈕，避免整頁白屏。
 */
export default class ErrorBoundary extends Component<Props, State> {
  state: State = { hasError: false, error: null };

  static getDerivedStateFromError(error: Error): State {
    return { hasError: true, error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    // 可在這裡串接遠端錯誤監控（Sentry 等）
    console.error('[ErrorBoundary]', error, info);
  }

  handleRetry = () => {
    this.setState({ hasError: false, error: null });
  };

  render() {
    if (this.state.hasError) {
      if (this.props.fallback) return this.props.fallback;
      const isEn = typeof document !== 'undefined' && document.documentElement.lang === 'en';
      return (
        <div className="error-boundary">
          <div className="error-icon" aria-hidden="true">{isEn ? '[WARN]' : '[警告]'}</div>
          <h2 className="error-title">{isEn ? 'Page Render Error' : '頁面出現錯誤'}</h2>
          <p className="error-msg">
            {this.state.error?.message ?? (isEn ? 'An unexpected error occurred. Please retry.' : '發生未知錯誤，請重試。')}
          </p>
          <button className="btn btn-primary" onClick={this.handleRetry}>
            {isEn ? 'Reload View' : '重新載入'}
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}
