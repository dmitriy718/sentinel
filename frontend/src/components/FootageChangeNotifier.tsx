import { useEffect } from 'react';
import { useToast } from '@/components/ToastContext';
import { FOOTAGE_CHANGE_EVENT, type FootageChangeAccepted } from '@/lib/api';

/**
 * Shows one consistent message whenever an action was turned into an owner
 * change request instead of being applied (HTTP 202 from the API).
 */
export function FootageChangeNotifier() {
  const { addToast } = useToast();

  useEffect(() => {
    const onPending = (event: Event) => {
      const data = (event as CustomEvent<FootageChangeAccepted>).detail;
      const change = data?.change_request;
      if (!change) return;
      const message = change.status === 'pending'
        ? `${change.description}: sent for owner approval (${change.approved_by.length}/${change.required_approvals}). See Settings → System → Footage Changes.`
        : `${change.description}: approved; it applies after ${change.execute_after ? new Date(change.execute_after).toLocaleString() : 'the waiting period'}.`;
      addToast(message, 'info');
    };
    window.addEventListener(FOOTAGE_CHANGE_EVENT, onPending);
    return () => window.removeEventListener(FOOTAGE_CHANGE_EVENT, onPending);
  }, [addToast]);

  return null;
}
