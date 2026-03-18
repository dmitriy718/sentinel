import { cn } from '@/lib/utils';
import type { InputHTMLAttributes, SelectHTMLAttributes } from 'react';

interface InputProps extends InputHTMLAttributes<HTMLInputElement> {
  label?: string;
  error?: string | null;
}

export function Input({ label, error, className, id, ...props }: InputProps) {
  return (
    <div>
      {label && (
        <label htmlFor={id} className="block text-sm font-medium text-content-body mb-1.5">
          {label}
        </label>
      )}
      <input
        id={id}
        aria-invalid={error ? 'true' : undefined}
        aria-describedby={error && id ? `${id}-error` : undefined}
        className={cn(
          'w-full px-4 py-3 rounded-xl border bg-white text-content',
          'font-body text-sm placeholder:text-content-subtle',
          'transition-all duration-200',
          'focus:outline-none focus:ring-2',
          error
            ? 'border-red-400 focus:ring-red-200 focus:border-red-500'
            : 'border-border focus:ring-accent-blue/20 focus:border-accent-blue',
          className,
        )}
        {...props}
      />
      {error && id && (
        <p id={`${id}-error`} className="mt-1 text-xs text-red-600" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}

interface SelectFieldProps extends SelectHTMLAttributes<HTMLSelectElement> {
  label?: string;
  error?: string | null;
  options: { value: string; label: string; disabled?: boolean }[];
}

export function SelectField({ label, error, options, className, id, ...props }: SelectFieldProps) {
  return (
    <div>
      {label && (
        <label htmlFor={id} className="block text-sm font-medium text-content-body mb-1.5">
          {label}
        </label>
      )}
      <select
        id={id}
        aria-invalid={error ? 'true' : undefined}
        aria-describedby={error && id ? `${id}-error` : undefined}
        className={cn(
          'w-full px-4 py-3 rounded-xl border bg-white text-content',
          'font-body text-sm appearance-none',
          'transition-all duration-200',
          'focus:outline-none focus:ring-2',
          error
            ? 'border-red-400 focus:ring-red-200 focus:border-red-500'
            : 'border-border focus:ring-accent-blue/20 focus:border-accent-blue',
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
      {error && id && (
        <p id={`${id}-error`} className="mt-1 text-xs text-red-600" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}
