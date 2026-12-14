import type { FaceAudience, FaceRelease, FootageChangeRequest } from '@/lib/api';

export type PeopleRole = 'owner' | 'admin' | 'viewer';

export interface PeopleViewer {
  id: number;
  role: PeopleRole;
}

export const PRIVACY_COOLING_OFF_MS = 24 * 60 * 60 * 1000;
export const RECENT_ERASURE_MS = 30 * 24 * 60 * 60 * 1000;

export const AUDIENCE_OPTIONS: Array<{ value: FaceAudience; label: string }> = [
  { value: 'public_facing', label: 'Public-facing (customers, visitors)' },
  { value: 'employee_only', label: 'Employees only' },
  { value: 'consented_population', label: 'Consented people only' },
  { value: 'residential_private', label: 'Private residence' },
];

/** Audiences that expand biometric processing and therefore need a second approval. */
export const WIDENING_AUDIENCES: ReadonlySet<string> = new Set(['employee_only', 'consented_population']);

export const SITE_TYPES: Array<{ value: string; label: string }> = [
  { value: 'retail', label: 'Retail' },
  { value: 'office', label: 'Office' },
  { value: 'k12_school', label: 'K-12 school' },
  { value: 'residential', label: 'Residential' },
  { value: 'venue', label: 'Venue' },
  { value: 'other', label: 'Other' },
];

const BAND_LABELS: Record<string, string> = {
  strong: 'Strong match',
  possible: 'Possible match',
  weak: 'Weak match',
};

export function audienceLabel(value: string | null | undefined): string {
  return AUDIENCE_OPTIONS.find((option) => option.value === value)?.label ?? 'Not classified';
}

export function bandLabel(value: string | null | undefined): string {
  return (value && BAND_LABELS[value]) || 'Match band not recorded';
}

export function normalizeRole(role: string | undefined | null): PeopleRole {
  if (role === 'owner' || role === 'admin') return role;
  return 'viewer';
}

export function formatWhen(value: string | null | undefined): string {
  return value ? new Date(value).toLocaleString() : '—';
}

export function formatDate(value: string | null | undefined): string {
  return value ? new Date(value).toLocaleDateString() : '—';
}

export function errorMessage(err: unknown, fallback: string): string {
  const e = err as { response?: { data?: { detail?: unknown } }; message?: string };
  const detail = e.response?.data?.detail;
  if (typeof detail === 'string' && detail) return detail;
  if (Array.isArray(detail) && detail.length > 0) {
    const first = detail[0] as { msg?: string };
    if (first?.msg) return first.msg;
  }
  return e.message || fallback;
}

/** "Expires in 3 days 4 h" style countdown for retention deadlines. */
export function expiresLabel(expiresAt: string | null | undefined, now: number): string | null {
  if (!expiresAt) return null;
  const remaining = new Date(expiresAt).getTime() - now;
  if (Number.isNaN(remaining)) return null;
  if (remaining <= 0) return 'Expired — will be erased shortly';
  const hours = Math.floor(remaining / 3_600_000);
  const days = Math.floor(hours / 24);
  if (days >= 1) return `Expires in ${days} day${days === 1 ? '' : 's'} ${hours % 24} h`;
  if (hours >= 1) return `Expires in ${hours} h`;
  const minutes = Math.max(1, Math.floor(remaining / 60_000));
  return `Expires in ${minutes} min`;
}

export function releaseActive(release: FaceRelease, now: number): boolean {
  return !release.revoked_at && new Date(release.term_end).getTime() > now;
}

export function releaseState(release: FaceRelease, now: number): 'Active' | 'Revoked' | 'Ended' {
  if (release.revoked_at) return 'Revoked';
  return new Date(release.term_end).getTime() > now ? 'Active' : 'Ended';
}

/** Who can approve a pending widening change, in plain words. */
export function approverHint(ownerCount: number): string {
  return ownerCount > 1
    ? 'Another owner can approve.'
    : 'An admin can approve, or the owner can re-confirm after 24 hours.';
}

export interface ApprovalOption {
  /** Whether to show an Approve (or Re-confirm) button to this user. */
  show: boolean;
  label: 'Approve' | 'Re-confirm';
  /** Explanation shown when the user cannot approve this request yet. */
  note: string | null;
}

/**
 * Dual control for privacy-expanding face changes: the requester cannot be
 * the second approver, except a single owner re-confirming after 24 hours.
 * Admins may approve face requests only.
 */
export function approvalOption(
  request: FootageChangeRequest,
  viewer: PeopleViewer,
  ownerCount: number,
  now: number,
): ApprovalOption {
  const hidden = (note: string | null): ApprovalOption => ({ show: false, label: 'Approve', note });
  if (request.status !== 'pending') return hidden(null);
  const alreadyApproved = request.approved_by.includes(viewer.id);
  if (viewer.role === 'admin') {
    if (!request.action.startsWith('faces.')) return hidden('Only owners can approve this change.');
    if (alreadyApproved) return hidden('You already approved this change.');
    return { show: true, label: 'Approve', note: null };
  }
  if (viewer.role !== 'owner') return hidden(null);
  const mine = request.requested_by === viewer.id || alreadyApproved;
  if (!mine) return { show: true, label: 'Approve', note: null };
  if (ownerCount <= 1) {
    const created = request.created_at ? new Date(request.created_at).getTime() : NaN;
    const readyAt = created + PRIVACY_COOLING_OFF_MS;
    if (!Number.isNaN(created) && now >= readyAt) {
      return { show: true, label: 'Re-confirm', note: 'The 24-hour cooling-off period has passed.' };
    }
    return hidden(
      Number.isNaN(created)
        ? 'An admin can approve this, or you can re-confirm after 24 hours.'
        : `An admin can approve this now, or you can re-confirm after ${new Date(readyAt).toLocaleString()}.`,
    );
  }
  return hidden('Another owner must approve your request.');
}

export async function sha256Hex(file: Blob): Promise<string> {
  const buffer = await file.arrayBuffer();
  const digest = await crypto.subtle.digest('SHA-256', new Uint8Array(buffer));
  return Array.from(new Uint8Array(digest))
    .map((byte) => byte.toString(16).padStart(2, '0'))
    .join('');
}
