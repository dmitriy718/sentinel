import { X, Keyboard, AlertTriangle } from 'lucide-react';

interface HotkeyNotification {
  id: number;
  message: string;
  type: 'success' | 'error';
}

interface HotkeyToastProps {
  notifications: HotkeyNotification[];
  onDismiss: (id: number) => void;
}

export default function HotkeyToast({ notifications, onDismiss }: HotkeyToastProps) {
  if (notifications.length === 0) return null;

  return (
    <div
      role="status"
      aria-live="polite"
      className="fixed bottom-20 md:bottom-6 md:top-4 md:bottom-auto right-4 z-50 space-y-2 max-w-sm"
    >
      {notifications.map((n) => (
        <div
          key={n.id}
          className={`flex items-start gap-3 p-4 rounded-lg shadow-lg animate-slide-in-right ${
            n.type === 'success'
              ? 'bg-emerald-900/90 border border-emerald-700/50'
              : 'bg-red-900/90 border border-red-700/50'
          }`}
        >
          {n.type === 'success' ? (
            <Keyboard className="w-5 h-5 text-emerald-400 flex-shrink-0 mt-0.5" aria-hidden="true" />
          ) : (
            <AlertTriangle className="w-5 h-5 text-red-400 flex-shrink-0 mt-0.5" aria-hidden="true" />
          )}
          <p className="text-sm text-slate-200 flex-1">{n.message}</p>
          <button
            type="button"
            aria-label="Dismiss hotkey notification"
            onClick={() => onDismiss(n.id)}
            className="p-0.5 rounded hover:bg-white/10 text-slate-400 flex-shrink-0"
          >
            <X className="w-4 h-4" aria-hidden="true" />
          </button>
        </div>
      ))}
    </div>
  );
}
