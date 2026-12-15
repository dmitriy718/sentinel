import { useEffect, useState } from 'react';
import { useToast } from '@/components/ToastContext';
import { auth, FOOTAGE_CHANGE_EVENT, type FootageChangeAccepted } from '@/lib/api';

/**
 * Shows one consistent message whenever an action was turned into an owner
 * change request instead of being applied (HTTP 202 from the API).
 */
export function FootageChangeNotifier({ userRole }: { userRole?: string }) {
  const { addToast } = useToast();
  const [fetchedRole, setFetchedRole] = useState<string | null>(null);

  useEffect(() => {
    if (userRole) return;
    let active = true;
    auth.me()
      .then(({ data }) => {
        if (active) setFetchedRole(data.role || 'viewer');
      })
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, [userRole]);

  const effectiveRole = userRole ?? fetchedRole ?? 'viewer';
  const isOwner = effectiveRole === 'owner';

  useEffect(() => {
    const onPending = (event: Event) => {
      const data = (event as CustomEvent<FootageChangeAccepted>).detail;
      const change = data?.change_request;
      if (!change) return;
      const followUp = isOwner
        ? 'See Settings → System → Footage Changes to review and approve.'
        : 'An owner must approve this in Settings → System → Footage Changes.';
      const message = change.status === 'pending'
        ? `${change.description}: sent for owner approval (${change.approved_by.length}/${change.required_approvals}). ${followUp}`
        : `${change.description}: approved; it applies after ${change.execute_after ? new Date(change.execute_after).toLocaleString() : 'the waiting period'}.`;
      addToast(message, 'info');
    };
    window.addEventListener(FOOTAGE_CHANGE_EVENT, onPending);
    return () => window.removeEventListener(FOOTAGE_CHANGE_EVENT, onPending);
  }, [addToast, isOwner]);

  return null;
}
