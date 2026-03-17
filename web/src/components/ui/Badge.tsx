import { cn } from '@/lib/utils';

interface BadgeProps {
  variant?: 'blue' | 'amber' | 'emerald' | 'outline';
  children: React.ReactNode;
  className?: string;
  dot?: boolean;
}

const variants = {
  blue: 'bg-accent-blue-pale text-accent-blue border-blue-200',
  amber: 'bg-amber-50 text-amber-700 border-amber-200',
  emerald: 'bg-emerald-50 text-emerald-700 border-emerald-200',
  outline: 'bg-transparent text-content-muted border-border',
};

export function Badge({ variant = 'blue', children, className, dot }: BadgeProps) {
  return (
    <span
      className={cn(
        'inline-flex items-center gap-2 px-3 py-1 rounded-full text-xs font-heading font-semibold tracking-wide uppercase border',
        variants[variant],
        className,
      )}
    >
      {dot && (
        <span className={cn(
          'w-1.5 h-1.5 rounded-full animate-pulse-slow',
          variant === 'emerald' ? 'bg-emerald-500' : variant === 'amber' ? 'bg-amber-500' : 'bg-accent-blue',
        )} />
      )}
      {children}
    </span>
  );
}
