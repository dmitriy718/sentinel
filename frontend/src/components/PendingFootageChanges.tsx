import { useCallback, useEffect, useState } from 'react';
import { Check, Loader2, ShieldCheck, X } from 'lucide-react';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/Card';
import { Badge } from '@/components/ui/Badge';
import { useToast } from '@/components/ToastContext';
import { footage, type FootageChangeList, type FootageChangeRequest, type TenantUserRole } from '@/lib/api';

const STATUS_VARIANT: Record<FootageChangeRequest['status'], 'medium' | 'info' | 'success' | 'critical' | 'low'> = {
  pending: 'medium',
  approved: 'info',
  executed: 'success',
  failed: 'critical',
  rejected: 'low',
  expired: 'low',
};

function formatWhen(value: string | null): string {
  return value ? new Date(value).toLocaleString() : '—';
}

function describeParams(change: FootageChangeRequest): string {
  const params = change.params;
  if (typeof params.retention_days === 'number') return `New retention: ${params.retention_days} days`;
  if (typeof params.incident_id === 'number') return `Incident #${params.incident_id}`;
  if (typeof params.older_than_days === 'number') return `Archived clips older than ${params.older_than_days} days`;
  if (typeof params.user_id === 'number') return `User #${params.user_id}`;
  if (typeof params.summary === 'string' && params.summary) return params.summary;
  return '';
}

/**
 * Footage is evidence: changes to it need owner sign-off. This card lists
 * requests for the tenant and lets owners approve or stop them.
 */
export function PendingFootageChanges({ refreshKey = 0 }: { refreshKey?: number }) {
  const { addToast } = useToast();
  const [data, setData] = useState<FootageChangeList | null>(null);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [users, setUsers] = useState<TenantUserRole[]>([]);

  const load = useCallback(() => {
    footage.listChanges().then(({ data: list }) => {
      setData(list);
      if (list.can_approve) {
        footage.listUsers().then(({ data: u }) => setUsers(u.users)).catch(() => setUsers([]));
      }
    }).catch(() => setData(null));
  }, []);

  const changeOwnership = async (target: TenantUserRole) => {
    setBusyId(-target.id);
    try {
      const response = target.is_owner
        ? await footage.removeOwner(target.id)
        : await footage.promoteOwner(target.id);
      if (response.status !== 202) {
        addToast(target.is_owner ? 'Owner removed' : 'Owner added', 'success');
      }
      load();
    } catch (err: unknown) {
      const e = err as { response?: { data?: { detail?: string } }; message?: string };
      addToast(e.response?.data?.detail || e.message || 'Could not change ownership', 'error');
    } finally {
      setBusyId(null);
    }
  };

  useEffect(() => {
    load();
  }, [load, refreshKey]);

  const act = async (change: FootageChangeRequest, decision: 'approve' | 'reject') => {
    setBusyId(change.id);
    try {
      const { data: updated } = decision === 'approve'
        ? await footage.approve(change.id)
        : await footage.reject(change.id);
      if (decision === 'reject') {
        addToast('Change stopped', 'success');
      } else if (updated.status === 'executed') {
        addToast('Approved and applied', 'success');
      } else if (updated.status === 'failed') {
        addToast(updated.failure_reason || 'The change could not be applied', 'error');
      } else if (updated.status === 'approved') {
        addToast('Approved — Sentinel will apply this change', 'success');
      } else {
        addToast('Approval recorded; another owner must approve', 'success');
      }
      load();
    } catch (err: unknown) {
      const e = err as { response?: { data?: { detail?: string } }; message?: string };
      addToast(e.response?.data?.detail || e.message || 'Could not update the change request', 'error');
    } finally {
      setBusyId(null);
    }
  };

  if (!data) return null;
  const open = data.requests.filter((r) => r.status === 'pending' || r.status === 'approved');
  const recent = data.requests.filter((r) => r.status !== 'pending' && r.status !== 'approved').slice(0, 5);

  return (
    <Card variant="glass">
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <ShieldCheck className="w-4 h-4 text-horizon-500" /> Footage Changes
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        <p className="text-xs text-slate-400">
          Recorded footage is locked. Only owners can change it
          {data.approvals_required > 1 ? ', and two different owners must approve each change.' : '.'}
        </p>
        {open.length === 0 && <p className="text-sm text-slate-500">No footage changes are waiting.</p>}
        {[...open, ...recent].map((change) => {
          const isOpen = change.status === 'pending' || change.status === 'approved';
          return (
            <div key={change.id} className="rounded-lg border border-slate-700 p-3 text-sm" data-testid="footage-change">
              <div className="flex items-center justify-between gap-2">
                <span className="font-medium text-slate-200">{change.description}</span>
                <Badge variant={STATUS_VARIANT[change.status]}>{change.status}</Badge>
              </div>
              {describeParams(change) && <p className="text-xs text-slate-400 mt-1">{describeParams(change)}</p>}
              <p className="text-xs text-slate-500 mt-1">
                Approvals {change.approved_by.length}/{change.required_approvals}
                {change.status === 'pending' && ` · expires ${formatWhen(change.expires_at)}`}
                {change.status === 'approved' && ` · applies after ${formatWhen(change.execute_after)}`}
              </p>
              {change.failure_reason && <p className="text-xs text-red-400 mt-1">{change.failure_reason}</p>}
              {data.can_approve && isOpen && (
                <div className="flex gap-2 mt-2">
                  {change.status === 'pending' && !change.approved_by.includes(data.current_user_id ?? -1) && (
                    <button
                      type="button"
                      className="btn-primary text-xs py-1.5 flex items-center gap-1"
                      disabled={busyId === change.id}
                      onClick={() => act(change, 'approve')}
                    >
                      {busyId === change.id ? <Loader2 className="w-3 h-3 animate-spin" /> : <Check className="w-3 h-3" />}
                      Approve
                    </button>
                  )}
                  <button
                    type="button"
                    className="btn-secondary text-xs py-1.5 flex items-center gap-1"
                    disabled={busyId === change.id}
                    onClick={() => act(change, 'reject')}
                  >
                    <X className="w-3 h-3" /> {change.status === 'pending' ? 'Reject' : 'Stop'}
                  </button>
                </div>
              )}
            </div>
          );
        })}
        {data.can_approve && users.length > 0 && (
          <div className="pt-2 border-t border-slate-800">
            <p className="section-label mb-2">Owners</p>
            <p className="text-xs text-slate-500 mb-2">
              Adding or removing an owner needs the other owners&apos; approval. Removing an owner without their
              consent waits 7 days, and they can stop it.
            </p>
            {users.map((u) => (
              <div key={u.id} className="flex items-center justify-between py-1 text-sm" data-testid="tenant-user">
                <span className="text-slate-300">
                  {u.email} <span className="text-xs text-slate-500">({u.role})</span>
                </span>
                <button
                  type="button"
                  className="btn-secondary text-xs py-1"
                  disabled={busyId === -u.id || (u.is_owner && data.owner_count <= 1)}
                  onClick={() => changeOwnership(u)}
                >
                  {u.is_owner ? 'Remove owner' : 'Make owner'}
                </button>
              </div>
            ))}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
