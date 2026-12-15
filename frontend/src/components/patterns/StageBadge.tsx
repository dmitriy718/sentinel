import { AlertOctagon, AlertTriangle, Eye, HeartPulse, Info } from 'lucide-react';
import { cn } from '@/lib/utils';
import { STAGE_PRESENTATION, type PatternStageName } from '@/lib/patterns';

const STAGE_ICONS: Record<PatternStageName, typeof Eye> = {
  early_warning: Eye,
  alert: AlertTriangle,
  critical: AlertOctagon,
  welfare: HeartPulse,
  info: Info,
};

export interface StageBadgeProps {
  stage: PatternStageName | string;
  size?: 'xs' | 'sm';
  className?: string;
}

/**
 * Stage badge that pairs a distinct non-color icon + visible text label.
 * `welfare` (`person_down`) uses a dedicated non-red teal medical/welfare style.
 */
export default function StageBadge({ stage, size = 'sm', className }: StageBadgeProps) {
  const key = (stage in STAGE_PRESENTATION ? stage : 'info') as PatternStageName;
  const meta = STAGE_PRESENTATION[key];
  const Icon = STAGE_ICONS[key];

  return (
    <span
      data-stage={key}
      className={cn(
        'inline-flex items-center gap-1 rounded-full border font-semibold tracking-wide',
        size === 'xs' ? 'px-2 py-0.5 text-[10px]' : 'px-2.5 py-0.5 text-[11px]',
        meta.badgeClass,
        className,
      )}
    >
      <Icon className={cn('shrink-0', size === 'xs' ? 'h-3 w-3' : 'h-3.5 w-3.5')} aria-hidden="true" />
      <span>{meta.label}</span>
    </span>
  );
}
