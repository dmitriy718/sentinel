import { Component } from 'react';
import type { ErrorInfo, ReactNode } from 'react';
import { SentinelLogo } from '@/components/ui/Logo';
import { AlertTriangle, ChevronDown, ChevronUp, RotateCcw } from 'lucide-react';

interface ErrorBoundaryProps {
  children: ReactNode;
}

interface ErrorBoundaryState {
  hasError: boolean;
  error: Error | null;
  errorInfo: ErrorInfo | null;
  showDetails: boolean;
}

export default class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  constructor(props: ErrorBoundaryProps) {
    super(props);
    this.state = {
      hasError: false,
      error: null,
      errorInfo: null,
      showDetails: false,
    };
  }

  static getDerivedStateFromError(error: Error): Partial<ErrorBoundaryState> {
    return { hasError: true, error };
  }

  componentDidCatch(error: Error, errorInfo: ErrorInfo): void {
    this.setState({ errorInfo });
    // Log to console for debugging — in production this would go to a monitoring service
    console.error('[Sentinel] Uncaught error:', error, errorInfo);
  }

  handleReload = (): void => {
    window.location.reload();
  };

  toggleDetails = (): void => {
    this.setState((prev) => ({ showDetails: !prev.showDetails }));
  };

  render(): ReactNode {
    if (this.state.hasError) {
      const { error, errorInfo, showDetails } = this.state;

      return (
        <div
          className="min-h-screen flex items-center justify-center p-6"
          style={{ background: '#0c111d' }}
        >
          <div className="max-w-lg w-full text-center space-y-8">
            {/* Logo */}
            <div className="flex justify-center">
              <SentinelLogo size="lg" />
            </div>

            {/* Error Icon */}
            <div className="flex justify-center">
              <div
                className="w-16 h-16 rounded-2xl flex items-center justify-center"
                style={{
                  background: 'rgba(239, 68, 68, 0.1)',
                  border: '1px solid rgba(239, 68, 68, 0.2)',
                }}
              >
                <AlertTriangle className="w-8 h-8 text-red-400" />
              </div>
            </div>

            {/* Message */}
            <div className="space-y-3">
              <h2 className="text-xl font-semibold text-white">
                Something went wrong
              </h2>
              <p className="text-sm text-slate-400 leading-relaxed max-w-sm mx-auto">
                {error?.message || 'An unexpected error occurred in the application.'}
              </p>
            </div>

            {/* Reload Button */}
            <button
              type="button"
              onClick={this.handleReload}
              className="inline-flex items-center gap-2.5 px-6 py-3 rounded-lg text-sm font-semibold text-slate-950 transition-all duration-200 hover:brightness-110 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-amber-400"
              style={{
                background: 'linear-gradient(135deg, #f59e0b, #d97706)',
                boxShadow: '0 0 20px rgba(245, 158, 11, 0.15)',
              }}
            >
              <RotateCcw className="w-4 h-4" />
              Reload Application
            </button>

            {/* Details Toggle */}
            <div className="pt-2">
              <button
                onClick={this.toggleDetails}
                className="inline-flex items-center gap-1.5 text-xs text-slate-500 hover:text-slate-400 transition-colors duration-200"
              >
                {showDetails ? (
                  <ChevronUp className="w-3.5 h-3.5" />
                ) : (
                  <ChevronDown className="w-3.5 h-3.5" />
                )}
                {showDetails ? 'Hide Details' : 'Show Details'}
              </button>

              {showDetails && (
                <div
                  className="mt-4 rounded-lg p-4 text-left overflow-auto max-h-64"
                  style={{
                    background: 'rgba(15, 23, 42, 0.8)',
                    border: '1px solid rgba(42, 53, 72, 0.5)',
                  }}
                >
                  <p className="text-xs font-mono text-red-400 mb-3 break-all">
                    {error?.toString()}
                  </p>
                  {!import.meta.env.PROD && errorInfo?.componentStack && (
                    <pre className="text-[11px] font-mono text-slate-500 whitespace-pre-wrap break-all leading-relaxed">
                      {errorInfo.componentStack}
                    </pre>
                  )}
                </div>
              )}
            </div>
          </div>
        </div>
      );
    }

    return this.props.children;
  }
}
