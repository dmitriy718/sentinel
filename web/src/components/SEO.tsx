import { Helmet } from 'react-helmet-async';
import { COMPANY } from '@/lib/utils';

interface SEOProps {
  title?: string;
  description?: string;
  path?: string;
  noIndex?: boolean;
}

const SITE_URL = 'https://horizonsvc.com';
const DEFAULT_TITLE = `${COMPANY.product} \u2014 Edge-First Camera Intelligence | ${COMPANY.name}`;
const DEFAULT_DESC = 'Local camera alerts, structured event search, people analytics, incidents, and device health for supported ARM64 Jetson and x86 CUDA deployments.';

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

/** JSON-LD SoftwareApplication schema for Sentinel AI */
export function ProductSchema() {
  const schema = {
    '@context': 'https://schema.org',
    '@type': 'SoftwareApplication',
    name: COMPANY.product,
    description: 'Edge-first camera operations with local object detection, structured search, people analytics, incident evidence, and device health on supported ARM64 Jetson or x86 CUDA hardware.',
    applicationCategory: 'SecurityApplication',
    operatingSystem: 'Linux',
    publisher: { '@type': 'Organization', name: COMPANY.name },
    offers: {
      '@type': 'AggregateOffer',
      priceCurrency: 'USD',
      lowPrice: 149,
      highPrice: 499,
      offerCount: 3,
      url: `${SITE_URL}/pricing`,
    },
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
