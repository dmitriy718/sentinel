import { useEffect, useRef, useState } from 'react';
import { cn } from '@/lib/utils';
import { useReducedMotion } from '@/hooks/useReducedMotion';
import type { LucideIcon } from 'lucide-react';

interface StatCardProps {
  title: string;
  value: number;
  icon: LucideIcon;
  color?: 'amber' | 'emerald' | 'blue' | 'red' | 'violet' | 'slate' | 'cyan';
  subtitle?: string;
  trend?: { value: number; positive: boolean };
  className?: string;
}

const colorMap = {
  amber: {
    icon: 'text-horizon-400',
    iconBg: 'rgba(245, 158, 11, 0.08)',
    value: 'text-horizon-400',
    glow: 'rgba(245, 158, 11, 0.04)',
  },
  emerald: {
    icon: 'text-emerald-400',
    iconBg: 'rgba(52, 211, 153, 0.08)',
    value: 'text-emerald-400',
    glow: 'rgba(52, 211, 153, 0.04)',
  },
  blue: {
    icon: 'text-blue-400',
    iconBg: 'rgba(96, 165, 250, 0.08)',
    value: 'text-blue-400',
    glow: 'rgba(96, 165, 250, 0.04)',
  },
  red: {
    icon: 'text-red-400',
    iconBg: 'rgba(248, 113, 113, 0.08)',
    value: 'text-red-400',
    glow: 'rgba(248, 113, 113, 0.04)',
  },
  violet: {
    icon: 'text-violet-400',
    iconBg: 'rgba(167, 139, 250, 0.08)',
    value: 'text-violet-400',
    glow: 'rgba(167, 139, 250, 0.04)',
  },
  slate: {
    icon: 'text-slate-400',
    iconBg: 'rgba(148, 163, 184, 0.08)',
    value: 'text-slate-300',
    glow: 'transparent',
  },
  cyan: {
    icon: 'text-cyan-400',
    iconBg: 'rgba(34, 211, 238, 0.08)',
    value: 'text-cyan-400',
    glow: 'rgba(34, 211, 238, 0.04)',
  },
};

function useCountUp(target: number, duration = 600, reducedMotion = false) {
  const [count, setCount] = useState(target);
  const prevTarget = useRef(target);

  useEffect(() => {
    const start = prevTarget.current;
    prevTarget.current = target;
    if (reducedMotion || start === target) {
      setCount(target);
      return;
    }

    let raf = 0;
    const startTime = performance.now();
    const step = (now: number) => {
      const progress = Math.min((now - startTime) / duration, 1);
      const eased = 1 - Math.pow(1 - progress, 3);
      setCount(Math.round(start + (target - start) * eased));
      if (progress < 1) raf = requestAnimationFrame(step);
    };
    raf = requestAnimationFrame(step);
    return () => cancelAnimationFrame(raf);
  }, [target, duration, reducedMotion]);

  return reducedMotion ? target : count;
}

export function StatCard({ title, value, icon: Icon, color = 'amber', subtitle, trend, className }: StatCardProps) {
  const reducedMotion = useReducedMotion();
  const displayValue = useCountUp(value, 600, reducedMotion);
  const colors = colorMap[color];

  return (
    <div
      className={cn('glass-card p-5 animate-fade-in relative overflow-hidden', className)}
      style={{ boxShadow: `0 0 40px ${colors.glow}` }}
    >
      {/* Subtle gradient accent */}
      <div
        className="absolute top-0 right-0 w-24 h-24 rounded-full opacity-[0.03]"
        style={{ background: `radial-gradient(circle, ${colors.glow.replace('0.04', '1')}, transparent)`, filter: 'blur(20px)' }}
      />

      <div className="flex items-start justify-between relative">
        <div className="space-y-2">
          <p className="section-label">{title}</p>
          <p className={cn('stat-value', colors.value)}>{displayValue.toLocaleString()}</p>
          {subtitle && <p className="text-xs text-slate-500">{subtitle}</p>}
          {trend && (
            <p className={cn('text-xs font-semibold', trend.positive ? 'text-emerald-400' : 'text-red-400')}>
              {trend.positive ? '+' : ''}{trend.value}% from yesterday
            </p>
          )}
        </div>
        <div
          className={cn('p-2.5 rounded-lg', colors.icon)}
          style={{ background: colors.iconBg }}
        >
          <Icon className="w-5 h-5" />
        </div>
      </div>
    </div>
  );
}
