import { Badge } from '@/components/ui/Badge';
import { Card } from '@/components/ui/Card';
import { ContactForm } from '@/components/forms/ContactForm';
import { COMPANY } from '@/lib/utils';
import { Mail, Phone, MapPin, Clock } from 'lucide-react';

const contactInfo = [
  { icon: Mail, label: 'Email', value: COMPANY.email, href: `mailto:${COMPANY.email}` },
  { icon: Phone, label: 'Phone', value: COMPANY.phone, href: `tel:${COMPANY.phone.replace(/[^\d+]/g, '')}` },
  { icon: MapPin, label: 'Service Area', value: 'Central Florida', href: undefined },
  { icon: Clock, label: 'Response Time', value: 'Within 1 business day', href: undefined },
];

export function Contact() {
  return (
    <section className="pt-32 pb-20 bg-surface">
      <div className="max-w-7xl mx-auto px-5">
        <div className="grid lg:grid-cols-2 gap-16">
          {/* Left */}
          <div>
            <Badge variant="blue" dot className="mb-4">Contact</Badge>
            <h1 className="font-display text-hero text-content mb-6">
              Let's talk about your security.
            </h1>
            <p className="text-lg text-content-body leading-relaxed mb-10">
              Whether you have questions about Sentinel, want to discuss a custom deployment,
              or just want to learn more about edge AI surveillance — we're here. No chatbots,
              no phone trees. Real people who built the product.
            </p>

            <div className="space-y-4">
              {contactInfo.map(({ icon: Icon, label, value, href }) => (
                <div key={label} className="flex items-center gap-4">
                  <div className="w-10 h-10 rounded-xl bg-accent-blue-pale flex items-center justify-center flex-shrink-0">
                    <Icon size={18} className="text-accent-blue" />
                  </div>
                  <div>
                    <p className="text-xs text-content-muted font-heading uppercase tracking-wide">{label}</p>
                    {href ? (
                      <a href={href} className="text-sm font-medium text-content hover:text-accent-blue transition-colors no-underline">
                        {value}
                      </a>
                    ) : (
                      <p className="text-sm font-medium text-content">{value}</p>
                    )}
                  </div>
                </div>
              ))}
            </div>
          </div>

          {/* Right: form */}
          <div className="lg:sticky lg:top-28">
            <Card padding="lg" className="shadow-elevated">
              <h3 className="font-heading text-lg font-semibold text-content mb-1">Send Us a Message</h3>
              <p className="text-sm text-content-muted mb-6">We'll get back to you within one business day.</p>
              <ContactForm />
            </Card>
          </div>
        </div>
      </div>
    </section>
  );
}
