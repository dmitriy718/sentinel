import { cn } from '@/lib/utils';
import { Link } from 'react-router-dom';

interface LogoProps {
  size?: 'sm' | 'md' | 'lg';
  className?: string;
  dark?: boolean;
}

const iconSizes = { sm: 28, md: 34, lg: 44 };
const textSizes = { sm: 'text-sm', md: 'text-base', lg: 'text-xl' };
const subSizes = { sm: 'text-[8px]', md: 'text-[10px]', lg: 'text-xs' };

export function Logo({ size = 'md', className, dark }: LogoProps) {
  const s = iconSizes[size]!;
  return (
    <Link to="/" className={cn('flex items-center gap-2.5 no-underline', className)}>
      <svg width={s} height={s} viewBox="0 0 48 48" fill="none" className="flex-shrink-0">
        <path
          d="M24 4L6 12v12c0 11.1 7.7 21.5 18 24 10.3-2.5 18-12.9 18-24V12L24 4z"
          fill={dark ? '#1E293B' : '#EFF6FF'}
          stroke="#2563EB"
          strokeWidth="1.5"
        />
        <line x1="10" y1="26" x2="38" y2="26" stroke="#2563EB" strokeWidth="1.5" strokeLinecap="round" opacity="0.5" />
        <ellipse cx="24" cy="20" rx="7" ry="5" fill="none" stroke="#2563EB" strokeWidth="1.5" />
        <circle cx="24" cy="20" r="2.5" fill="#2563EB" />
        <circle cx="23" cy="19" r="0.8" fill="#BFDBFE" opacity="0.9" />
      </svg>
      <div className="min-w-0">
        <span className={cn(
          'font-heading font-bold leading-tight tracking-tight block',
          textSizes[size],
          dark ? 'text-white' : 'text-content',
        )}>
          Sentinel
        </span>
        <span className={cn(
          'font-heading font-semibold leading-none tracking-[0.15em] uppercase block -mt-0.5',
          subSizes[size],
          dark ? 'text-blue-400' : 'text-accent-blue',
        )}>
          by Horizon
        </span>
      </div>
    </Link>
  );
}
