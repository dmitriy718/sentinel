import { loadStripe } from '@stripe/stripe-js';

const key = import.meta.env.VITE_STRIPE_PUBLISHABLE_KEY as string | undefined;

export const stripePromise = key ? loadStripe(key) : null;

export const PLANS = [
  {
    id: 'basic',
    name: 'Basic',
    price: 14900,
    period: 'month',
    setup: 99900,
    cameras: 1,
    popular: false,
    features: [
      'Person & vehicle detection',
      'Telegram alerts',
      '7-day clip storage',
      'Email support',
      'Mobile dashboard access',
    ],
  },
  {
    id: 'standard',
    name: 'Standard',
    price: 29900,
    period: 'month',
    setup: 149900,
    cameras: 2,
    popular: true,
    features: [
      'Everything in Basic',
      'Theft & loitering detection',
      'People counting analytics',
      'All alert channels (email, SMS, WhatsApp)',
      '30-day clip storage',
      'Phone & email support',
    ],
  },
  {
    id: 'premium',
    name: 'Premium',
    price: 49900,
    period: 'month',
    setup: 249900,
    cameras: 4,
    popular: false,
    features: [
      'Everything in Standard',
      'Fighting & vandalism detection',
      'Parking management',
      'AI video search',
      'Priority alerting',
      '90-day clip storage',
      'Dedicated account manager',
    ],
  },
] as const;

export type Plan = typeof PLANS[number];

export async function createCheckoutSession(planId: string): Promise<string | null> {
  const apiUrl = import.meta.env.VITE_API_URL as string | undefined;
  if (!apiUrl) return null;

  const res = await fetch(`${apiUrl}/api/billing/create-checkout-session`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ plan_id: planId }),
  });

  if (!res.ok) return null;
  const data = await res.json() as { session_url: string };
  return data.session_url;
}
