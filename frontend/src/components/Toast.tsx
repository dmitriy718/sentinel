import { createContext, useCallback, useContext, useState, useEffect, useRef } from 'react';
import type { ReactNode } from 'react';
import { X, CheckCircle, AlertTriangle, Info, XCircle } from 'lucide-react';
import { cn } from '@/lib/utils';

type ToastType = 'success' | 'error' | 'info' | 'warning';

interface Toast {
  id: number;
  message: string;
  type: ToastType;
  exiting: boolean;
}

interface ToastContextValue {
  addToast: (message: string, type?: ToastType) => void;
}

const ToastContext = createContext<ToastContextValue | null>(null);

const TOAST_DURATION = 5000;
const EXIT_ANIMATION_MS = 300;

const toastConfig: Record<ToastType, { bg: string; border: string; iconColor: string; accentBar: string; Icon: typeof CheckCircle }> = {
  success: {
    bg: 'bg-slate-900/95',
    border: 'border-amber-500/30',
    iconColor: 'text-amber-400',
    accentBar: 'bg-amber-500',
    Icon: CheckCircle,
  },
  error: {
    bg: 'bg-slate-900/95',
    border: 'border-red-500/40',
    iconColor: 'text-red-400',
    accentBar: 'bg-red-500',
    Icon: XCircle,
  },
  info: {
    bg: 'bg-slate-900/95',
    border: 'border-blue-500/30',
    iconColor: 'text-blue-400',
    accentBar: 'bg-blue-500',
    Icon: Info,
  },
  warning: {
    bg: 'bg-slate-900/95',
    border: 'border-amber-500/30',
    iconColor: 'text-amber-400',
    accentBar: 'bg-amber-500',
    Icon: AlertTriangle,
  },
};

let nextId = 1;

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const timersRef = useRef<Map<number, ReturnType<typeof setTimeout>>>(new Map());

  const removeToast = useCallback((id: number) => {
    // Start exit animation
    setToasts((prev) => prev.map((t) => (t.id === id ? { ...t, exiting: true } : t)));

    // Remove after animation completes
    setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id));
    }, EXIT_ANIMATION_MS);
  }, []);

  const addToast = useCallback(
    (message: string, type: ToastType = 'info') => {
      const id = nextId++;
      setToasts((prev) => [...prev, { id, message, type, exiting: false }]);

      // Auto-dismiss
      const timer = setTimeout(() => {
        removeToast(id);
        timersRef.current.delete(id);
      }, TOAST_DURATION);

      timersRef.current.set(id, timer);
    },
    [removeToast],
  );

  const handleDismiss = useCallback(
    (id: number) => {
      const timer = timersRef.current.get(id);
      if (timer) {
        clearTimeout(timer);
        timersRef.current.delete(id);
      }
      removeToast(id);
    },
    [removeToast],
  );

  // Cleanup on unmount
  useEffect(() => {
    const currentTimers = timersRef.current;
    return () => {
      currentTimers.forEach((timer) => clearTimeout(timer));
      currentTimers.clear();
    };
  }, []);

  return (
    <ToastContext value={{ addToast }}>
      {children}
      {/* Toast container — bottom-center, slide up */}
      {toasts.length > 0 && (
        <div className="fixed bottom-6 left-1/2 -translate-x-1/2 z-50 space-y-2 w-auto max-w-md min-w-[280px]">
          {toasts.map((toast) => {
            const cfg = toastConfig[toast.type];
            return (
              <div
                key={toast.id}
                className={cn(
                  'relative flex items-center gap-3 px-5 py-3.5 rounded-xl border shadow-2xl backdrop-blur-md overflow-hidden',
                  'transition-all duration-300 ease-out',
                  toast.exiting
                    ? 'opacity-0 translate-y-3 scale-95'
                    : 'opacity-100 translate-y-0 scale-100 animate-slide-in-up',
                  cfg.bg,
                  cfg.border,
                )}
              >
                {/* Accent bar on left edge */}
                <div className={cn('absolute left-0 top-0 bottom-0 w-1 rounded-l-xl', cfg.accentBar)} />
                <cfg.Icon
                  className={cn('w-5 h-5 flex-shrink-0', cfg.iconColor)}
                />
                <p className="text-sm text-slate-200 flex-1 leading-snug font-medium">
                  {toast.message}
                </p>
                <button
                  onClick={() => handleDismiss(toast.id)}
                  className="p-1 rounded-lg hover:bg-white/10 text-slate-500 hover:text-slate-200 flex-shrink-0 transition-colors duration-150"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              </div>
            );
          })}
        </div>
      )}
    </ToastContext>
  );
}

export function useToast(): ToastContextValue {
  const context = useContext(ToastContext);
  if (!context) {
    throw new Error('useToast must be used within a ToastProvider');
  }
  return context;
}
