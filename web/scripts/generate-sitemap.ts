/**
 * Build-time sitemap generator.
 * Writes public/sitemap.xml (and dist/sitemap.xml if dist/ exists).
 */

import { existsSync, mkdirSync, writeFileSync } from 'fs';
import { dirname, resolve } from 'path';

const SITE_URL = 'https://horizonsvc.com';
const TODAY = new Date().toISOString().split('T')[0];

const routes = [
  { path: '/', priority: '1.0', changefreq: 'weekly' },
  { path: '/platform', priority: '0.9', changefreq: 'monthly' },
  { path: '/solutions', priority: '0.9', changefreq: 'monthly' },
  { path: '/pricing', priority: '0.9', changefreq: 'weekly' },
  { path: '/demo', priority: '0.9', changefreq: 'monthly' },
  { path: '/about', priority: '0.7', changefreq: 'monthly' },
  { path: '/compare', priority: '0.8', changefreq: 'monthly' },
  { path: '/resources', priority: '0.7', changefreq: 'weekly' },
  { path: '/edgelab', priority: '0.9', changefreq: 'weekly' },
  { path: '/sentinel/edgelab', priority: '0.8', changefreq: 'weekly' },
  { path: '/contact', priority: '0.8', changefreq: 'monthly' },
  { path: '/privacy', priority: '0.3', changefreq: 'yearly' },
  { path: '/terms', priority: '0.3', changefreq: 'yearly' },
  { path: '/cookies', priority: '0.3', changefreq: 'yearly' },
];

const xml = `<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
${routes
  .map(
    (r) => `  <url>
    <loc>${SITE_URL}${r.path}</loc>
    <lastmod>${TODAY}</lastmod>
    <changefreq>${r.changefreq}</changefreq>
    <priority>${r.priority}</priority>
  </url>`,
  )
  .join('\n')}
</urlset>
`;

const publicOutPath = resolve(import.meta.dirname, '../public/sitemap.xml');
mkdirSync(dirname(publicOutPath), { recursive: true });
writeFileSync(publicOutPath, xml, 'utf-8');
console.log(`Sitemap written to ${publicOutPath} (${routes.length} URLs)`);

const distDir = resolve(import.meta.dirname, '../dist');
if (existsSync(distDir)) {
  const distOutPath = resolve(distDir, 'sitemap.xml');
  writeFileSync(distOutPath, xml, 'utf-8');
  console.log(`Sitemap written to ${distOutPath} (${routes.length} URLs)`);
}
