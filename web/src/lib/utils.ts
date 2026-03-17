export function cn(...classes: (string | boolean | undefined | null)[]): string {
  return classes.filter(Boolean).join(' ');
}

export function formatPrice(cents: number): string {
  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency: 'USD',
    minimumFractionDigits: 0,
  }).format(cents / 100);
}

export const COMPANY = {
  name: 'Horizon Services',
  product: 'Sentinel AI',
  email: 'support@horizonsvc.com',
  phone: '(407) 555-0199',
  address: 'Central Florida',
  year: 2026,
} as const;
