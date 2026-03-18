import { cn } from '@/lib/utils';
import type { InputHTMLAttributes, SelectHTMLAttributes } from 'react';

interface InputProps extends InputHTMLAttributes<HTMLInputElement> {
  label?: string;
}

export function Input({ label, className, id, ...props }: InputProps) {
  return (
    <div>
      {label && (
        <label htmlFor={id} className="block text-sm font-medium text-content-body mb-1.5">
          {label}
        </label>
      )}
      <input
        id={id}
        className={cn(
          'w-full px-4 py-3 rounded-xl border border-border bg-white text-content',
          'font-body text-sm placeholder:text-content-subtle',
          'transition-all duration-200',
          'focus:outline-none focus:ring-2 focus:ring-accent-blue/20 focus:border-accent-blue',
          className,
        )}
        {...props}
      />
    </div>
  );
}

interface SelectFieldProps extends SelectHTMLAttributes<HTMLSelectElement> {
  label?: string;
  options: { value: string; label: string; disabled?: boolean }[];
}

export function SelectField({ label, options, className, id, ...props }: SelectFieldProps) {
  return (
    <div>
      {label && (
        <label htmlFor={id} className="block text-sm font-medium text-content-body mb-1.5">
          {label}
        </label>
      )}
      <select
        id={id}
        className={cn(
          'w-full px-4 py-3 rounded-xl border border-border bg-white text-content',
          'font-body text-sm appearance-none',
          'transition-all duration-200',
          'focus:outline-none focus:ring-2 focus:ring-accent-blue/20 focus:border-accent-blue',
          className,
        )}
        {...props}
      >
        {options.map((opt) => (
          <option key={opt.value || 'placeholder'} value={opt.value} disabled={opt.disabled}>
            {opt.label}
          </option>
        ))}
      </select>
    </div>
  );
}
