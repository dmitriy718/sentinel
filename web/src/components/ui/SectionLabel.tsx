import { cn } from '@/lib/utils';

interface SectionLabelProps {
  children: React.ReactNode;
  className?: string;
  center?: boolean;
}

export function SectionLabel({ children, className, center }: SectionLabelProps) {
  return (
    <p
      className={cn(
        'font-heading text-xs font-semibold tracking-[0.2em] uppercase text-accent-blue mb-4',
        center && 'text-center',
        className,
      )}
    >
      {children}
    </p>
  );
}
