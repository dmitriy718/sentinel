import { Store, Warehouse, ParkingSquare, Building2, ShieldCheck } from 'lucide-react';

const industries = [
  { icon: Store, label: 'Retail' },
  { icon: Warehouse, label: 'Warehousing' },
  { icon: ParkingSquare, label: 'Parking' },
  { icon: Building2, label: 'Corporate' },
  { icon: ShieldCheck, label: 'Security' },
];

export function TrustBar() {
  return (
    <section className="bg-surface-alt border-y border-border py-8">
      <div className="max-w-7xl mx-auto px-5">
        <div className="flex flex-col md:flex-row items-center justify-between gap-6">
          <p className="text-sm text-content-muted font-heading font-medium whitespace-nowrap">
            Protecting businesses across Greenville, Spartanburg, and the Upstate SC area
          </p>
          <div className="flex items-center gap-8 md:gap-12">
            {industries.map(({ icon: Icon, label }) => (
              <div key={label} className="flex items-center gap-2 text-content-subtle">
                <Icon size={18} strokeWidth={1.5} />
                <span className="text-sm font-medium hidden sm:inline">{label}</span>
              </div>
            ))}
          </div>
        </div>
      </div>
    </section>
  );
}
