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
  phone: '(864) 555-0199',
  address: 'Greenville / Spartanburg, SC area',
  year: 2026,
} as const;
