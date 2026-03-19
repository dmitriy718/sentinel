import { describe, it, expect } from 'vitest';
import { validateField, validateForm, formatApiError, RULES } from '@/lib/validation';

describe('validateField', () => {
  it('returns null for valid required fields', () => {
    expect(validateField('name', 'Jane Smith', RULES.name)).toBeNull();
  });

  it('returns error for empty required fields', () => {
    expect(validateField('name', '', RULES.name)).toBe('Please enter your full name');
    expect(validateField('name', '  ', RULES.name)).toBe('Please enter your full name');
  });

  it('returns null for empty optional fields', () => {
    expect(validateField('phone', '', RULES.phone)).toBeNull();
    expect(validateField('phone', '  ', RULES.phone)).toBeNull();
  });

  it('validates email format', () => {
    expect(validateField('email', 'test@example.com', RULES.email)).toBeNull();
    expect(validateField('email', 'not-an-email', RULES.email)).toBe('Please enter a valid email address');
    expect(validateField('email', 'missing@domain', RULES.email)).toBe('Please enter a valid email address');
  });

  it('validates phone format', () => {
    expect(validateField('phone', '(864) 305-3993', RULES.phone)).toBeNull();
    expect(validateField('phone', '+1-864-305-3993', RULES.phone)).toBeNull();
    expect(validateField('phone', 'abc', RULES.phone)).toBe('Please enter a valid phone number');
  });

  it('validates minLength', () => {
    expect(validateField('message', 'short', RULES.message)).toBe('Please provide more detail (at least 24 characters)');
    expect(validateField('message', 'This is a long enough message for validation', RULES.message)).toBeNull();
  });

  it('returns null when no rule is provided', () => {
    expect(validateField('unknown', 'anything', undefined)).toBeNull();
  });
});

describe('validateForm', () => {
  it('returns empty array for valid form data', () => {
    const data = {
      name: 'Jane Smith',
      email: 'jane@example.com',
      organization: 'Acme Corp',
    };
    const errors = validateForm(data, {
      name: RULES.name,
      email: RULES.email,
      organization: RULES.organization,
    });
    expect(errors).toHaveLength(0);
  });

  it('returns errors for invalid fields', () => {
    const data = {
      name: '',
      email: 'bad-email',
      organization: 'A',
    };
    const errors = validateForm(data, {
      name: RULES.name,
      email: RULES.email,
      organization: RULES.organization,
    });
    expect(errors).toHaveLength(3);
    expect(errors.find(e => e.field === 'name')).toBeDefined();
    expect(errors.find(e => e.field === 'email')).toBeDefined();
    expect(errors.find(e => e.field === 'organization')).toBeDefined();
  });
});

describe('formatApiError', () => {
  it('returns network error message for status 0', () => {
    const msg = formatApiError(0);
    expect(msg).toContain('Unable to reach');
  });

  it('returns network error message for 5xx', () => {
    const msg = formatApiError(500);
    expect(msg).toContain('Unable to reach');
  });

  it('returns rate limit message for 429', () => {
    const msg = formatApiError(429);
    expect(msg).toContain('Too many requests');
  });

  it('extracts detail from 422 response', () => {
    const msg = formatApiError(422, JSON.stringify({ detail: 'Invalid email format' }));
    expect(msg).toBe('Invalid email format');
  });

  it('returns generic message for 4xx', () => {
    const msg = formatApiError(400);
    expect(msg).toContain('problem with your submission');
  });
});
