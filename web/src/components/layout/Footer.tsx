import { Link } from 'react-router-dom';
import { Logo } from '@/components/ui/Logo';
import { COMPANY } from '@/lib/utils';
import { Shield, Mail, Phone, MapPin } from 'lucide-react';

const columns = [
  {
    title: 'Product',
    links: [
      { label: 'Platform', to: '/platform' },
      { label: 'Solutions', to: '/solutions' },
      { label: 'Pricing', to: '/pricing' },
      { label: 'EdgeLab CI', to: '/edgelab' },
      { label: 'Sentinel Hardware Lab', to: '/sentinel/edgelab?ref=sentinel' },
      { label: 'Compare', to: '/compare' },
      { label: 'Request Demo', to: '/demo' },
    ],
  },
  {
    title: 'Company',
    links: [
      { label: 'About Us', to: '/about' },
      { label: 'Resources', to: '/resources' },
      { label: 'Contact', to: '/contact' },
    ],
  },
  {
    title: 'Legal',
    links: [
      { label: 'Privacy Policy', to: '/privacy' },
      { label: 'Terms of Service', to: '/terms' },
      { label: 'Cookie Policy', to: '/cookies' },
    ],
  },
];

export function Footer() {
  return (
    <footer className="bg-surface-dark text-slate-400 relative grain-overlay-dark overflow-hidden">
      <div className="relative z-10 max-w-7xl mx-auto px-5 pt-16 pb-24 md:pb-8">
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-5 gap-10 mb-12">
          {/* Brand */}
          <div className="lg:col-span-2">
            <Logo dark size="lg" className="mb-4" />
            <p className="text-sm text-slate-400 max-w-xs leading-relaxed mb-6">
              Edge-first camera operations with local capture, inference, and storage.
              Optional external notification paths stay under operator control.
            </p>
            <div className="flex flex-col gap-2 text-sm">
              <a href={`mailto:${COMPANY.email}`} className="flex items-center gap-2 text-slate-400 hover:text-white transition-colors no-underline">
                <Mail size={14} /> {COMPANY.email}
              </a>
              <a href={`tel:${COMPANY.phone.replace(/[^\d+]/g, '')}`} className="flex items-center gap-2 text-slate-400 hover:text-white transition-colors no-underline">
                <Phone size={14} /> {COMPANY.phone}
              </a>
              <span className="flex items-center gap-2">
                <MapPin size={14} /> {COMPANY.address}
              </span>
            </div>
          </div>

          {/* Columns */}
          {columns.map((col) => (
            <div key={col.title}>
              <h4 className="font-heading font-semibold text-white text-sm mb-4">{col.title}</h4>
              <ul className="space-y-2.5">
                {col.links.map((link) => (
                  <li key={link.to}>
                    <Link
                      to={link.to}
                      className="text-sm text-slate-400 hover:text-white transition-colors no-underline"
                    >
                      {link.label}
                    </Link>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>

        {/* Bottom bar */}
        <div className="border-t border-white/10 pt-8 flex flex-col md:flex-row items-center justify-between gap-4">
          <p className="text-xs text-slate-400">
            &copy; {COMPANY.year} {COMPANY.name}. All rights reserved.
          </p>
          <div className="flex items-center gap-4 text-xs text-slate-400">
            <span className="flex items-center gap-1.5">
              <Shield size={12} className="text-blue-400" />
              Edge-first local processing
            </span>
            <span>&middot;</span>
            <button
              type="button"
              className="hover:text-white transition-colors"
              onClick={() =>
                window.dispatchEvent(
                  new Event('sentinel:open-cookie-settings'),
                )
              }
            >
              Cookie Settings
            </button>
          </div>
        </div>
      </div>
    </footer>
  );
}
