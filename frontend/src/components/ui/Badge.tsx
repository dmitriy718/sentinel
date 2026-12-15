import { cn } from '@/lib/utils';
import type { HTMLAttributes } from 'react';

const variants = {
  critical: 'badge-critical',
  high: 'badge-high',
  medium: 'badge-medium',
  low: 'badge-low',
  info: 'badge-info',
  success: 'badge-success',
  online: 'badge bg-emerald-500/15 text-emerald-400 border border-emerald-500/20',
  offline: 'badge bg-red-500/15 text-red-400 border border-red-500/20',
  live: 'badge bg-emerald-500/15 text-emerald-400 border border-emerald-500/20',
} as const;

interface BadgeProps extends HTMLAttributes<HTMLSpanElement> {
  variant?: keyof typeof variants;
}

export function Badge({ variant = 'info', className, children, ...props }: BadgeProps) {
  return (
    <span className={cn(variants[variant], className)} {...props}>
      {children}
    </span>
  );
}

export function StatusDot({ status, className }: { status: 'online' | 'offline' | 'warning'; className?: string }) {
  return (
    <span
      className={cn(
        'inline-block w-2 h-2 rounded-full',
        status === 'online' && 'bg-emerald-400 animate-pulse-dot',
        status === 'offline' && 'bg-red-400',
        status === 'warning' && 'bg-amber-400 animate-pulse-dot',
        className
      )}
    >
      <span className="sr-only">{status}</span>
    </span>
  );
}
