import { Helmet } from 'react-helmet-async';
import { COMPANY } from '@/lib/utils';

interface SEOProps {
  title?: string;
  description?: string;
  path?: string;
  noIndex?: boolean;
}

const SITE_URL = 'https://horizonsvc.com';
const DEFAULT_TITLE = `${COMPANY.product} \u2014 Privacy-First Edge AI Surveillance | ${COMPANY.name}`;
const DEFAULT_DESC = 'AI-powered security cameras that process everything locally. No cloud. No data leaks. Edge AI surveillance for businesses that value privacy.';

export function SEO({ title, description, path = '', noIndex }: SEOProps) {
  const fullTitle = title ? `${title} | ${COMPANY.product}` : DEFAULT_TITLE;
  const desc = description ?? DEFAULT_DESC;
  const url = `${SITE_URL}${path}`;

  return (
    <Helmet>
      <title>{fullTitle}</title>
      <meta name="description" content={desc} />
      <link rel="canonical" href={url} />

      {/* Open Graph */}
      <meta property="og:title" content={fullTitle} />
      <meta property="og:description" content={desc} />
      <meta property="og:url" content={url} />
      <meta property="og:type" content="website" />
      <meta property="og:site_name" content={COMPANY.product} />
      <meta property="og:image" content={`${SITE_URL}/og-image.png`} />
      <meta property="og:image:width" content="1200" />
      <meta property="og:image:height" content="630" />

      {/* Twitter */}
      <meta name="twitter:card" content="summary_large_image" />
      <meta name="twitter:title" content={fullTitle} />
      <meta name="twitter:description" content={desc} />
      <meta name="twitter:image" content={`${SITE_URL}/og-image.png`} />

      {noIndex && <meta name="robots" content="noindex, nofollow" />}
    </Helmet>
  );
}

/** JSON-LD Organization schema */
export function OrganizationSchema() {
  const schema = {
    '@context': 'https://schema.org',
    '@type': 'Organization',
    name: COMPANY.name,
    url: SITE_URL,
    logo: `${SITE_URL}/favicon.svg`,
    contactPoint: {
      '@type': 'ContactPoint',
      telephone: COMPANY.phone,
      contactType: 'sales',
      email: COMPANY.email,
      areaServed: 'US',
      availableLanguage: 'English',
    },
    address: {
      '@type': 'PostalAddress',
      addressLocality: 'Greenville',
      addressRegion: 'SC',
      addressCountry: 'US',
    },
  };

  return (
    <Helmet>
      <script type="application/ld+json">{JSON.stringify(schema)}</script>
    </Helmet>
  );
}

/** JSON-LD Product schema for Sentinel AI */
export function ProductSchema() {
  const schema = {
    '@context': 'https://schema.org',
    '@type': 'Product',
    name: COMPANY.product,
    description: 'Edge AI surveillance platform for businesses. Real-time camera monitoring, people counting, parking management, and smart search \u2014 all processed locally on NVIDIA Jetson with zero cloud dependency.',
    brand: { '@type': 'Brand', name: COMPANY.name },
    offers: [
      {
        '@type': 'Offer',
        name: 'Basic',
        price: '149',
        priceCurrency: 'USD',
        priceValidUntil: '2027-12-31',
        availability: 'https://schema.org/InStock',
      },
      {
        '@type': 'Offer',
        name: 'Standard',
        price: '299',
        priceCurrency: 'USD',
        priceValidUntil: '2027-12-31',
        availability: 'https://schema.org/InStock',
      },
      {
        '@type': 'Offer',
        name: 'Premium',
        price: '499',
        priceCurrency: 'USD',
        priceValidUntil: '2027-12-31',
        availability: 'https://schema.org/InStock',
      },
    ],
  };

  return (
    <Helmet>
      <script type="application/ld+json">{JSON.stringify(schema)}</script>
    </Helmet>
  );
}

/** JSON-LD FAQPage schema */
export function FAQSchema({ faqs }: { faqs: { question: string; answer: string }[] }) {
  const schema = {
    '@context': 'https://schema.org',
    '@type': 'FAQPage',
    mainEntity: faqs.map(faq => ({
      '@type': 'Question',
      name: faq.question,
      acceptedAnswer: {
        '@type': 'Answer',
        text: faq.answer,
      },
    })),
  };

  return (
    <Helmet>
      <script type="application/ld+json">{JSON.stringify(schema)}</script>
    </Helmet>
  );
}
