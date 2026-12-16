/** Form validation utilities with user-friendly error messages */

export interface FieldError {
  field: string;
  message: string;
}

export interface ValidationRule {
  required?: boolean;
  minLength?: number;
  maxLength?: number;
  pattern?: RegExp;
  message?: string;
}

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const PHONE_RE = /^[+]?[\d\s()./-]{7,20}$/;

export const RULES = {
  name: {
    required: true,
    minLength: 2,
    message: 'Please enter your full name',
  },
  email: {
    required: true,
    pattern: EMAIL_RE,
    message: 'Please enter a valid email address',
  },
  phone: {
    pattern: PHONE_RE,
    message: 'Please enter a valid phone number',
  },
  organization: {
    required: true,
    minLength: 2,
    message: 'Please enter your organization name',
  },
  message: {
    required: true,
    minLength: 24,
    message: 'Please provide more detail (at least 24 characters)',
  },
  subject: {
    required: true,
    minLength: 3,
    message: 'Please enter a subject',
  },
  inquiry_type: {
    required: true,
    message: 'Please select a reason for contact',
  },
  business: {
    required: true,
    minLength: 2,
    message: 'Please enter your business name',
  },
  cameras: {
    required: true,
    message: 'Please select the number of cameras you need',
  },
} as const satisfies Record<string, ValidationRule>;

export function validateField(
  name: string,
  value: string,
  rule?: ValidationRule,
): string | null {
  if (!rule) return null;

  const trimmed = value.trim();

  if (rule.required && !trimmed) {
    return rule.message ?? `This field is required`;
  }

  if (!trimmed) return null; // Optional field with no value — skip further checks

  if (rule.minLength && trimmed.length < rule.minLength) {
    return rule.message ?? `Must be at least ${rule.minLength} characters`;
  }

  if (rule.maxLength && trimmed.length > rule.maxLength) {
    return `Must be no more than ${rule.maxLength} characters`;
  }

  if (rule.pattern && !rule.pattern.test(trimmed)) {
    return rule.message ?? `Invalid format`;
  }

  return null;
}

export function validateForm(
  data: Record<string, string>,
  rules: Partial<typeof RULES>,
): FieldError[] {
  const errors: FieldError[] = [];

  for (const [field, rule] of Object.entries(rules)) {
    const value = data[field] ?? '';
    const error = validateField(field, value, rule);
    if (error) {
      errors.push({ field, message: error });
    }
  }

  return errors;
}

/** Format an API error response into a user-friendly message */
export function formatApiError(status: number, body?: string): string {
  if (status === 0 || status >= 500) {
    return 'Unable to reach our servers. Please check your connection and try again, or email us directly.';
  }
  if (status === 429) {
    return 'Too many requests. Please wait a moment and try again.';
  }
  if (status === 422 && body) {
    try {
      const parsed = JSON.parse(body);
      if (Array.isArray(parsed.detail)) {
        const msgs = parsed.detail
          .map((item: unknown) => {
            if (typeof item === 'string') return item;
            if (item && typeof item === 'object' && 'msg' in item) {
              return String((item as { msg?: unknown }).msg ?? '').replace(/^Value error,\s*/i, '');
            }
            return '';
          })
          .filter(Boolean);
        if (msgs.length > 0) return msgs.join('; ');
      }
      if (typeof parsed.detail === 'string' && parsed.detail.trim()) return parsed.detail;
    } catch { /* use default */ }
  }
  if (status >= 400 && status < 500) {
    return 'There was a problem with your submission. Please review your information and try again.';
  }
  return 'An unexpected error occurred. Please try again later.';
}
