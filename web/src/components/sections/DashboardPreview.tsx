import { SectionLabel } from '@/components/ui/SectionLabel';
import { Button } from '@/components/ui/Button';
import {
  Monitor, Activity, Users, Bell, Eye, ArrowRight, Search, FileText, CalendarClock,
} from 'lucide-react';

const screens = [
  {
    title: 'Live Dashboard & Health',
    desc: 'Cameras, occupancy, alerts, and service health — one glance at local operations.',
    icon: Monitor,
    prominent: true,
  },
  {
    title: 'Alerts & Incidents',
    desc: 'Every detection with clips; group alerts into cases with timelines and export.',
    icon: Bell,
    prominent: true,
  },
  {
    title: 'Structured Search',
    desc: 'Filter by time, camera, object, and severity without scrubbing an entire recording.',
    icon: Search,
    prominent: true,
  },
  {
    title: 'Analytics & Heat Map',
    desc: 'People counting, peaks, trends, and spatial activity density per camera.',
    icon: Activity,
    prominent: false,
  },
  {
    title: 'Profiles & Schedules',
    desc: 'Apply supported detection profiles automatically by time and day.',
    icon: CalendarClock,
    prominent: false,
  },
  {
    title: 'Digests & Retention',
    desc: 'Scheduled operational summaries with configurable local evidence retention.',
    icon: FileText,
    prominent: false,
  },
];

export function DashboardPreview() {
  return (
    <section className="py-24 bg-surface-alt overflow-hidden">
      <div className="max-w-7xl mx-auto px-5">
        <div className="text-center mb-16 scroll-reveal">
          <SectionLabel center>The Dashboard</SectionLabel>
          <h2 className="font-display text-section text-content mx-auto max-w-3xl mt-3">
            Core camera operations. One login. One edge-managed system.
          </h2>
          <p className="text-sm text-content-muted mt-4 max-w-2xl mx-auto">
            The navigation is capability-aware: operators see the tools enabled and supported by
            their installed license, hardware, and runtime.
          </p>
        </div>

        <div className="scroll-reveal mb-16">
          <div className="bg-surface-dark rounded-2xl border border-slate-700 shadow-elevated overflow-hidden">
            <div className="flex items-center gap-2 px-4 py-3 border-b border-slate-700">
              <div className="flex gap-1.5">
                <div className="w-3 h-3 rounded-full bg-red-500/70" />
                <div className="w-3 h-3 rounded-full bg-yellow-500/70" />
                <div className="w-3 h-3 rounded-full bg-green-500/70" />
              </div>
              <span className="text-xs text-slate-500 font-mono ml-3">sentinel.local — Dashboard</span>
            </div>

            <div className="p-6">
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 mb-6">
                {[
                  { icon: Users, label: 'People Inside', value: '12', color: 'text-amber-400' },
                  { icon: Bell, label: 'Alerts Today', value: '3', color: 'text-cyan-400' },
                  { icon: Eye, label: 'Cameras Online', value: '4/4', color: 'text-emerald-400' },
                  { icon: Activity, label: 'Services Healthy', value: '5/5', color: 'text-violet-400' },
                ].map(({ icon: Icon, label, value, color }) => (
                  <div key={label} className="bg-slate-800/60 rounded-xl p-4 border border-slate-700/50">
                    <div className="flex items-center gap-2 mb-2">
                      <Icon size={14} className={color} />
                      <span className="text-[10px] text-slate-500 uppercase tracking-wide">{label}</span>
                    </div>
                    <span className={`font-heading text-2xl font-bold ${color}`}>{value}</span>
                  </div>
                ))}
              </div>

              <div className="grid grid-cols-3 gap-3">
                <div className="col-span-2 grid grid-cols-2 gap-2">
                  {['Front Entrance', 'Parking Lot', 'Back Door', 'Warehouse'].map((cam, i) => (
                    <div
                      key={cam}
                      className="aspect-video bg-slate-900 rounded-lg border border-slate-700/50 flex flex-col items-center justify-center relative overflow-hidden"
                    >
                      <div className="absolute inset-0 bg-gradient-to-br from-slate-800/40 to-slate-900/60" />
                      <Monitor size={20} className="text-slate-600 mb-1 relative z-10" />
                      <span className="text-[10px] text-slate-500 relative z-10">{cam}</span>
                      <div
                        className={`absolute top-2 right-2 w-1.5 h-1.5 rounded-full ${i < 4 ? 'bg-emerald-400' : 'bg-red-400'} animate-pulse-slow`}
                      />
                      <span className="absolute top-2 left-2 text-[8px] text-slate-600 font-mono">
                        CAM-0{i + 1}
                      </span>
                    </div>
                  ))}
                </div>

                <div className="bg-slate-800/40 rounded-lg border border-slate-700/50 p-3">
                  <h4 className="text-[10px] text-slate-500 uppercase tracking-wide mb-3">Recent Alerts</h4>
                  {[
                    { type: 'Restricted-zone entry', time: '2m ago', severity: 'bg-amber-500' },
                    { type: 'Person detected', time: '12m ago', severity: 'bg-red-500' },
                    { type: 'After-hours motion', time: '1h ago', severity: 'bg-orange-500' },
                  ].map((alert) => (
                    <div
                      key={alert.type}
                      className="flex items-start gap-2 py-2 border-b border-slate-700/30 last:border-0"
                    >
                      <div className={`w-1.5 h-8 rounded-full ${alert.severity} flex-shrink-0 mt-0.5`} />
                      <div>
                        <p className="text-xs text-slate-300">{alert.type}</p>
                        <p className="text-[10px] text-slate-500">{alert.time}</p>
                      </div>
                    </div>
                  ))}
                  <div className="mt-3 pt-2 border-t border-slate-700/40 flex flex-wrap gap-1">
                    {['Heat map', 'Search', 'Incidents', 'Digest'].map((t) => (
                      <span key={t} className="text-[8px] px-1.5 py-0.5 rounded bg-slate-700/60 text-slate-400">
                        {t}
                      </span>
                    ))}
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>

        <div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-6">
          {screens.map(({ title, desc, icon: Icon, prominent }) => (
            <div
              key={title}
              className={`scroll-reveal text-center rounded-2xl border p-6 ${
                prominent
                  ? 'border-accent-blue/25 bg-accent-blue-pale/40 shadow-sm'
                  : 'border-border bg-surface-card'
              }`}
            >
              <div
                className={`w-12 h-12 rounded-xl flex items-center justify-center mx-auto mb-4 ${
                  prominent ? 'bg-white shadow-sm' : 'bg-accent-blue-pale'
                }`}
              >
                <Icon size={22} className="text-accent-blue" />
              </div>
              <h3 className="font-heading text-base font-semibold text-content mb-2">{title}</h3>
              <p className="text-sm text-content-body">{desc}</p>
            </div>
          ))}
        </div>

        <div className="text-center mt-12 scroll-reveal">
          <Button href="/platform" variant="secondary" className="mr-3">
            Full module list
          </Button>
          <Button href="/demo" variant="primary">
            See It Live <ArrowRight size={16} />
          </Button>
        </div>
      </div>
    </section>
  );
}
