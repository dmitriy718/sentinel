import { cn } from '@/lib/utils';
import type { HTMLAttributes } from 'react';

interface CardProps extends HTMLAttributes<HTMLDivElement> {
  hover?: boolean;
  padding?: 'sm' | 'md' | 'lg';
  border?: boolean;
}

const paddings = {
  sm: 'p-4',
  md: 'p-6',
  lg: 'p-8',
};

export function Card({ hover = true, padding = 'md', border = true, className, children, ...props }: CardProps) {
  return (
    <div
      className={cn(
        'bg-surface-card rounded-2xl',
        border && 'border border-border',
        'shadow-card',
        hover && 'transition-all duration-300 hover:shadow-card-hover hover:-translate-y-1',
        paddings[padding],
        className,
      )}
      {...props}
    >
      {children}
    </div>
  );
}
