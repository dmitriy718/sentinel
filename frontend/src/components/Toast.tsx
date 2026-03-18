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

const toastConfig: Record<ToastType, { bg: string; border: string; iconColor: string; Icon: typeof CheckCircle }> = {
  success: {
    bg: 'bg-emerald-950/90',
    border: 'border-emerald-700/40',
    iconColor: 'text-emerald-400',
    Icon: CheckCircle,
  },
  error: {
    bg: 'bg-red-950/90',
    border: 'border-red-700/40',
    iconColor: 'text-red-400',
    Icon: XCircle,
  },
  info: {
    bg: 'bg-blue-950/90',
    border: 'border-blue-700/40',
    iconColor: 'text-blue-400',
    Icon: Info,
  },
  warning: {
    bg: 'bg-amber-950/90',
    border: 'border-amber-700/40',
    iconColor: 'text-amber-400',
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
      {/* Toast container — bottom-right, stacked */}
      {toasts.length > 0 && (
        <div className="fixed bottom-6 right-6 z-50 space-y-2 max-w-sm">
          {toasts.map((toast) => {
            const config = toastConfig[toast.type];
            return (
              <div
                key={toast.id}
                className={cn(
                  'flex items-start gap-3 p-4 rounded-lg border shadow-lg backdrop-blur-sm',
                  'transition-all duration-300 ease-out',
                  toast.exiting
                    ? 'opacity-0 translate-x-4'
                    : 'opacity-100 translate-x-0 animate-slide-in-right',
                  config.bg,
                  config.border,
                )}
              >
                <config.Icon
                  className={cn('w-5 h-5 flex-shrink-0 mt-0.5', config.iconColor)}
                />
                <p className="text-sm text-slate-200 flex-1 leading-relaxed">
                  {toast.message}
                </p>
                <button
                  onClick={() => handleDismiss(toast.id)}
                  className="p-0.5 rounded hover:bg-white/10 text-slate-400 hover:text-slate-200 flex-shrink-0 transition-colors duration-150"
                >
                  <X className="w-4 h-4" />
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
