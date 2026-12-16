import { Link2, ShieldAlert, ShieldCheck } from 'lucide-react';
import { cn } from '@/lib/utils';

export interface ProvenanceSealInfo {
  /** Forward-secure RoT signing epoch index. */
  epochId: number;
  /** Whether the GOP SEI chain and RoT signature verified cleanly. */
  verified: boolean;
  /** Number of IDR-aligned GOPs chained via SEI NAL units. */
  gopCount?: number;
  /** Optional calibrated/uncalibrated GOP DCT splice anomaly score in [0, 1] (shown as decimal, never a percentage). */
  spliceScore?: number | null;
  /** Whether lossless Annex-B packet copy is active. */
  lossless?: boolean;
  /** Signing backend identifier from `/api/trust/provenance/epochs`. */
  backendType?: string;
  /** Whether hardware TPM 2.0 sealing is active on this host. */
  tpmPresent?: boolean;
}

export interface ProvenanceSealBadgeProps {
  provenance: ProvenanceSealInfo | null;
  stale?: boolean;
  compact?: boolean;
  elevated?: boolean;
  className?: string;
}

/**
 * Compact live HUD badge displaying forward-secure RoT epoch status,
 * lossless GOP SEI chain seal, and decimal splice-integrity score.
 */
export default function ProvenanceSealBadge({
  provenance,
  stale = false,
  compact = false,
  elevated = false,
  className,
}: ProvenanceSealBadgeProps) {
  if (!provenance) return null;

  const hasSpliceScore =
    typeof provenance.spliceScore === 'number' && Number.isFinite(provenance.spliceScore);
  const clampedSplice = hasSpliceScore
    ? Math.max(0, Math.min(1, provenance.spliceScore!))
    : null;
  const spliceFlagged = clampedSplice !== null && clampedSplice >= 0.5;
  const sealOk = provenance.verified && !spliceFlagged;

  return (
    <div
      role="group"
      aria-label="Provenance seal status"
      data-testid="live-provenance-seal"
      className={cn(
        'pointer-events-none absolute left-2 z-10 inline-flex max-w-xs flex-wrap items-center gap-1.5 rounded-md border px-2 py-1 font-mono text-[10px] shadow backdrop-blur-md',
        elevated ? 'bottom-11' : 'bottom-2',
        sealOk
          ? 'border-emerald-400/35 bg-slate-950/85 text-emerald-100'
          : 'border-amber-400/50 bg-slate-950/90 text-amber-100',
        stale && 'opacity-70 grayscale',
        className,
      )}
    >
      {sealOk ? (
        <ShieldCheck className="h-3 w-3 shrink-0 text-emerald-300" aria-hidden="true" />
      ) : (
        <ShieldAlert className="h-3 w-3 shrink-0 text-amber-300" aria-hidden="true" />
      )}
      <span className="font-semibold">
        {provenance.verified
          ? provenance.tpmPresent && provenance.backendType === 'tpm2'
            ? `TPM 2.0 RoT epoch #${provenance.epochId}`
            : `Forward-ratchet epoch #${provenance.epochId}`
          : 'Unverified seal'}
      </span>
      {!compact && (
        <>
          <span className="inline-flex items-center gap-0.5 text-slate-300">
            <Link2 className="h-2.5 w-2.5 shrink-0" aria-hidden="true" />
            <span>
              {typeof provenance.gopCount === 'number'
                ? `SEI ${provenance.gopCount} GOP`
                : provenance.lossless
                  ? 'SEI lossless'
                  : 'Clip receipt'}
            </span>
          </span>
          {clampedSplice !== null && (
            <span
              className={cn(
                'tabular-nums',
                spliceFlagged ? 'font-semibold text-amber-200' : 'text-slate-300',
              )}
            >
              splice {clampedSplice.toFixed(3)}
            </span>
          )}
        </>
      )}
    </div>
  );
}
