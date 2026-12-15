import { useId } from 'react';
import { cn } from '@/lib/utils';
import type { InputHTMLAttributes, SelectHTMLAttributes } from 'react';

interface InputProps extends InputHTMLAttributes<HTMLInputElement> {
  label?: string;
  error?: string | null;
}

export function Input({ label, error, className, id, ...props }: InputProps) {
  const generatedId = useId();
  const fieldId = id ?? generatedId;
  const errorId = `${fieldId}-error`;

  return (
    <div>
      {label && (
        <label htmlFor={fieldId} className="block text-sm font-medium text-content-body mb-1.5">
          {label}
        </label>
      )}
      <input
        id={fieldId}
        aria-invalid={!!error}
        aria-describedby={error ? errorId : undefined}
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
      {error && (
        <p id={errorId} className="mt-1 text-xs text-red-600" role="alert">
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
  const generatedId = useId();
  const fieldId = id ?? generatedId;
  const errorId = `${fieldId}-error`;

  return (
    <div>
      {label && (
        <label htmlFor={fieldId} className="block text-sm font-medium text-content-body mb-1.5">
          {label}
        </label>
      )}
      <select
        id={fieldId}
        aria-invalid={!!error}
        aria-describedby={error ? errorId : undefined}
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
      {error && (
        <p id={errorId} className="mt-1 text-xs text-red-600" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}
