import { useEffect, useRef, useState, useCallback } from 'react';
import { hotkeys as hotkeysApi, type HotkeyBinding } from '@/lib/api';

interface HotkeyNotification {
  id: number;
  message: string;
  type: 'success' | 'error';
}

let notifId = 0;

/**
 * Global keyboard shortcut listener.
 * Fetches hotkey bindings on mount, listens for matching key combos,
 * and triggers profile switches via the API.
 */
export function useHotkeyListener() {
  const [bindings, setBindings] = useState<HotkeyBinding[]>([]);
  const [notifications, setNotifications] = useState<HotkeyNotification[]>([]);
  const bindingsRef = useRef<HotkeyBinding[]>([]);

  const loadBindings = useCallback(() => {
    hotkeysApi.list()
      .then(({ data }) => {
        const enabled = data.filter(h => h.is_enabled);
        setBindings(enabled);
        bindingsRef.current = enabled;
      })
      .catch(() => {});
  }, []);

  const addNotification = useCallback((message: string, type: 'success' | 'error') => {
    const id = ++notifId;
    setNotifications(prev => [...prev, { id, message, type }]);
    setTimeout(() => {
      setNotifications(prev => prev.filter(n => n.id !== id));
    }, 4000);
  }, []);

  const dismissNotification = useCallback((id: number) => {
    setNotifications(prev => prev.filter(n => n.id !== id));
  }, []);

  useEffect(() => {
    loadBindings();
    // Refresh bindings every 60 seconds
    const interval = setInterval(loadBindings, 60000);

    const handleKeyDown = (e: KeyboardEvent) => {
      // Don't intercept when typing in inputs
      const tag = (e.target as HTMLElement).tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;

      // Build the combo string
      const parts: string[] = [];
      if (e.ctrlKey || e.metaKey) parts.push('ctrl');
      if (e.altKey) parts.push('alt');
      if (e.shiftKey) parts.push('shift');

      // Must have at least one modifier
      if (parts.length === 0) return;

      parts.push(e.key.toLowerCase());
      const combo = parts.join('+');

      const match = bindingsRef.current.find(b => b.key_combo === combo);
      if (!match) return;

      e.preventDefault();
      e.stopPropagation();

      hotkeysApi.trigger(combo)
        .then((response) => {
          if (response.status === 202) {
            // Switching profiles needs owner approval; the global notifier
            // explains what happens next.
            addNotification(`${match.name}: sent for owner approval`, 'success');
            return;
          }
          const { data } = response;
          addNotification(
            `${data.hotkey_name}: switched ${data.camera_name} to "${data.profile_name}"`,
            'success',
          );
        })
        .catch(() => {
          addNotification(`Failed to trigger hotkey: ${match.name}`, 'error');
        });
    };

    window.addEventListener('keydown', handleKeyDown);

    return () => {
      window.removeEventListener('keydown', handleKeyDown);
      clearInterval(interval);
    };
  }, [loadBindings, addNotification]);

  return { bindings, notifications, dismissNotification, reload: loadBindings };
}
