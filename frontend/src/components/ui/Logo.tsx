import { useId } from 'react';
import { cn } from '@/lib/utils';

interface LogoProps {
  size?: 'sm' | 'md' | 'lg';
  showText?: boolean;
  className?: string;
}

export function SentinelLogo({ size = 'md', showText = true, className }: LogoProps) {
  const uid = useId().replace(/:/g, '');
  const shieldGradId = `shieldGrad-${uid}`;
  const shieldStrokeId = `shieldStroke-${uid}`;
  const sizes = {
    sm: { icon: 28, text: 'text-sm', sub: 'text-[9px]' },
    md: { icon: 34, text: 'text-base', sub: 'text-[10px]' },
    lg: { icon: 48, text: 'text-xl', sub: 'text-xs' },
  };
  const s = sizes[size];

  return (
    <div className={cn('flex items-center gap-3', className)}>
      {/* Logo Mark: Shield with horizon line and lens */}
      <svg
        width={s.icon}
        height={s.icon}
        viewBox="0 0 48 48"
        fill="none"
        xmlns="http://www.w3.org/2000/svg"
        className="flex-shrink-0"
        aria-hidden={showText ? true : undefined}
        role={showText ? undefined : 'img'}
        aria-label={showText ? undefined : 'Sentinel logo'}
      >
        {/* Shield body */}
        <path
          d="M24 4L6 12v12c0 11.1 7.7 21.5 18 24 10.3-2.5 18-12.9 18-24V12L24 4z"
          fill={`url(#${shieldGradId})`}
          stroke={`url(#${shieldStrokeId})`}
          strokeWidth="1.5"
        />
        {/* Horizon line */}
        <line
          x1="10" y1="26" x2="38" y2="26"
          stroke="#f59e0b"
          strokeWidth="1.5"
          strokeLinecap="round"
          opacity="0.7"
        />
        {/* Horizon glow */}
        <line
          x1="14" y1="26" x2="34" y2="26"
          stroke="#fbbf24"
          strokeWidth="3"
          strokeLinecap="round"
          opacity="0.15"
        />
        {/* Eye/lens shape */}
        <ellipse
          cx="24" cy="20" rx="7" ry="5"
          fill="none"
          stroke="#f59e0b"
          strokeWidth="1.5"
        />
        {/* Pupil */}
        <circle cx="24" cy="20" r="2.5" fill="#f59e0b" />
        {/* Inner pupil highlight */}
        <circle cx="23" cy="19" r="0.8" fill="#fef3c7" opacity="0.8" />
        {/* Gradient definitions */}
        <defs>
          <linearGradient id={shieldGradId} x1="24" y1="4" x2="24" y2="40" gradientUnits="userSpaceOnUse">
            <stop stopColor="#1e293b" />
            <stop offset="1" stopColor="#0f172a" />
          </linearGradient>
          <linearGradient id={shieldStrokeId} x1="24" y1="4" x2="24" y2="40" gradientUnits="userSpaceOnUse">
            <stop stopColor="#f59e0b" stopOpacity="0.5" />
            <stop offset="0.5" stopColor="#f59e0b" stopOpacity="0.2" />
            <stop offset="1" stopColor="#f59e0b" stopOpacity="0.05" />
          </linearGradient>
        </defs>
      </svg>
      {showText && (
        <div className="min-w-0">
          <span className={cn('block font-display font-bold text-white leading-tight tracking-tight', s.text)}>
            Sentinel
          </span>
          <p className={cn('font-display font-medium leading-none tracking-wider uppercase', s.sub)}
             style={{ color: '#f59e0b' }}>
            by Horizon
          </p>
        </div>
      )}
    </div>
  );
}

export function HorizonFooter({ className }: { className?: string }) {
  return (
    <div className={cn('text-center', className)}>
      <p className="text-[11px] font-display tracking-wider uppercase" style={{ color: '#475569' }}>
        Powered by <span style={{ color: '#64748b' }} className="font-semibold">Horizon Services</span>
      </p>
    </div>
  );
}
