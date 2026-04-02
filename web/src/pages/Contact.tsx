import { SEO } from '@/components/SEO';
import { Badge } from '@/components/ui/Badge';
import { ContactForm } from '@/components/forms/ContactForm';
import { COMPANY } from '@/lib/utils';
import { Mail, Phone, MapPin, Clock, Building2, Shield } from 'lucide-react';

const contactInfo = [
  { icon: Mail, label: 'Business email', value: COMPANY.email, href: `mailto:${COMPANY.email}` },
  { icon: Phone, label: 'Phone', value: COMPANY.phone, href: `tel:${COMPANY.phone.replace(/[^\d+]/g, '')}` },
  { icon: MapPin, label: 'Service area', value: COMPANY.address, href: undefined },
  { icon: Clock, label: 'Response SLA', value: 'Business inquiries: within 1 business day', href: undefined },
];

export function Contact() {
  return (
    <>
    <SEO title="Contact Us" description="Contact Horizon Services about Sentinel AI edge surveillance. Business inquiries responded to within one business day." path="/contact" />
    <section className="pt-28 pb-24 bg-slate-50 min-h-screen">
      <div className="max-w-7xl mx-auto px-5">
        <div className="mb-12 max-w-2xl">
          <Badge variant="blue" dot className="mb-4">
            Contact
          </Badge>
          <h1 className="font-display text-4xl sm:text-5xl font-semibold text-slate-900 tracking-tight mb-4">
            Business inquiries
          </h1>
          <p className="text-lg text-slate-600 leading-relaxed">
            Horizon Services works directly with operators, integrators, and IT teams deploying Sentinel.
            Use the secure form to reach our team, or call {COMPANY.phone} if you want to speak with us directly.
            No third-party lead brokers, no outsourced call centers.
          </p>
        </div>

        <div className="grid lg:grid-cols-12 gap-10 lg:gap-14 items-start">
          {/* Sidebar — corporate trust column */}
          <aside className="lg:col-span-4 space-y-8">
            <div className="rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
              <div className="flex items-center gap-2 text-slate-900 font-heading font-semibold text-sm mb-5">
                <Building2 size={18} className="text-slate-500" />
                Horizon Services
              </div>
              <ul className="space-y-5">
                {contactInfo.map(({ icon: Icon, label, value, href }) => (
                  <li key={label} className="flex gap-4">
                    <div className="w-9 h-9 rounded-lg bg-slate-100 flex items-center justify-center flex-shrink-0">
                      <Icon size={16} className="text-slate-600" />
                    </div>
                    <div className="min-w-0">
                      <p className="text-[10px] font-heading font-semibold uppercase tracking-wider text-slate-500 mb-0.5">
                        {label}
                      </p>
                      {href ? (
                        <a
                          href={href}
                          className="text-sm font-medium text-slate-900 hover:text-accent-blue transition-colors no-underline break-all"
                        >
                          {value}
                        </a>
                      ) : (
                        <p className="text-sm font-medium text-slate-800 leading-snug">{value}</p>
                      )}
                    </div>
                  </li>
                ))}
              </ul>
            </div>

            <div className="rounded-xl border border-slate-200 bg-slate-900 text-slate-300 p-6">
              <div className="flex items-center gap-2 text-white font-heading text-sm font-semibold mb-3">
                <Shield size={18} className="text-amber-400" />
                Security &amp; privacy
              </div>
              <p className="text-xs leading-relaxed text-slate-400">
                Sentinel processes video on your premises. Questions about compliance, data handling, or
                deployment architecture are handled by engineers familiar with your stack — not a script. You can
                also call {COMPANY.phone} for direct assistance.
              </p>
            </div>
          </aside>

          {/* Main form panel */}
          <div className="lg:col-span-8">
            <div className="rounded-2xl border border-slate-200 bg-white shadow-[0_4px_24px_-4px_rgba(15,23,42,0.08)] overflow-hidden">
              <div className="bg-slate-900 px-6 sm:px-8 py-5 sm:py-6">
                <h2 className="font-heading text-lg sm:text-xl font-semibold text-white tracking-tight">
                  Secure inquiry form
                </h2>
                <p className="text-sm text-slate-400 mt-1.5 leading-relaxed max-w-2xl">
                  Complete all required fields. We use this information to route your request to the right specialist.
                </p>
              </div>
              <div className="px-6 sm:px-8 py-8 sm:py-10">
                <ContactForm />
              </div>
            </div>
          </div>
        </div>
      </div>
    </section>
    </>
  );
}
