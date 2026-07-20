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
      'Detection zones and local alert clips',
      'Telegram and email integrations',
      '7-day clip retention',
      'Local dashboard access',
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
      'People counting and activity heat maps',
      'Incident cases and structured search',
      'Optional SMS and WhatsApp integrations',
      '30-day clip retention',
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
      'Shared multi-camera inference runtime',
      'Profile schedules and timelapse review',
      'Priority alert delivery',
      '90-day clip retention',
      'Dedicated account manager',
    ],
  },
] as const;

export type Plan = (typeof PLANS)[number];
