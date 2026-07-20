export const PASSWORD_SYMBOLS = `!@#$%^&*()_+-=[]{};':"\\|,.<>/?`
export const MIN_PASSWORD_CHARACTERS = 12
export const MAX_PASSWORD_BYTES = 72

export interface PasswordPolicyChecks {
  minLength: boolean
  withinMaxBytes: boolean
  hasUppercase: boolean
  hasLowercase: boolean
  hasNumber: boolean
  hasSymbol: boolean
  hasNoWhitespace: boolean
}

export function checkPasswordPolicy(password: string): PasswordPolicyChecks {
  return {
    minLength: password.length >= MIN_PASSWORD_CHARACTERS,
    withinMaxBytes: new TextEncoder().encode(password).length <= MAX_PASSWORD_BYTES,
    hasUppercase: /[A-Z]/.test(password),
    hasLowercase: /[a-z]/.test(password),
    hasNumber: /\d/.test(password),
    hasSymbol: [...password].some((character) => PASSWORD_SYMBOLS.includes(character)),
    hasNoWhitespace: !/\s/.test(password),
  }
}

export function passwordPolicyIsValid(checks: PasswordPolicyChecks): boolean {
  return Object.values(checks).every(Boolean)
}

export const PASSWORD_RULE_LABELS: Array<{
  key: keyof PasswordPolicyChecks
  label: string
}> = [
  { key: 'minLength', label: 'At least 12 characters' },
  { key: 'withinMaxBytes', label: 'No more than 72 UTF-8 bytes' },
  { key: 'hasUppercase', label: 'At least 1 uppercase letter' },
  { key: 'hasLowercase', label: 'At least 1 lowercase letter' },
  { key: 'hasNumber', label: 'At least 1 number' },
  { key: 'hasSymbol', label: 'At least 1 supported symbol (!@#$%...)' },
  { key: 'hasNoWhitespace', label: 'No spaces or other whitespace' },
]
