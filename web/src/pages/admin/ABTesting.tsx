import { useState, useEffect, useCallback } from 'react';
import { Link } from 'react-router-dom';
import {
  DEFAULT_EXPERIMENT,
  getExperimentStats,
  getRecentConversions,
  calculateSignificance,
  resetExperimentData,
  type VariantStats,
  type ConversionRecord,
} from '@/lib/ab-testing';
import { COMPANY } from '@/lib/utils';
import { BarChart3, RefreshCw, Trash2, ArrowLeft, TrendingUp, Users, Target } from 'lucide-react';

export function ABTesting() {
  const [stats, setStats] = useState<VariantStats[]>([]);
  const [conversions, setConversions] = useState<ConversionRecord[]>([]);
  const [lastRefresh, setLastRefresh] = useState<Date>(new Date());

  const refresh = useCallback(() => {
    setStats(getExperimentStats());
    setConversions(getRecentConversions(20));
    setLastRefresh(new Date());
  }, []);

  useEffect(() => {
    refresh();
    const interval = setInterval(refresh, 10_000); // Auto-refresh every 10s
    return () => clearInterval(interval);
  }, [refresh]);

  const handleReset = () => {
    if (window.confirm('Reset all A/B test data? This cannot be undone. Variant assignments will be preserved.')) {
      resetExperimentData();
      refresh();
    }
  };

  const totalVisitors = stats.reduce((sum, s) => sum + s.visitors, 0);
  const totalConversions = stats.reduce((sum, s) => sum + s.conversions, 0);
  const overallRate = totalVisitors > 0 ? (totalConversions / totalVisitors * 100).toFixed(1) : '0.0';

  // Find best and worst performing variants
  const sorted = [...stats].sort((a, b) => b.conversionRate - a.conversionRate);
  const best = sorted[0];
  const control = stats.find(s => s.variant === 'A');

  return (
    <div className="min-h-screen bg-slate-50">
      {/* Header */}
      <header className="bg-white border-b border-slate-200 sticky top-0 z-10">
        <div className="max-w-6xl mx-auto px-4 sm:px-6 py-4 flex items-center justify-between">
          <div className="flex items-center gap-4">
            <Link to="/" className="text-slate-400 hover:text-slate-600 transition-colors">
              <ArrowLeft size={20} />
            </Link>
            <div>
              <h1 className="font-heading text-lg font-semibold text-slate-900 flex items-center gap-2">
                <BarChart3 size={20} className="text-blue-600" />
                A/B Testing Dashboard
              </h1>
              <p className="text-xs text-slate-500 mt-0.5">
                {DEFAULT_EXPERIMENT.name} &middot; {COMPANY.product}
              </p>
            </div>
          </div>
          <div className="flex items-center gap-3">
            <span className="text-xs text-slate-400">
              Updated {lastRefresh.toLocaleTimeString()}
            </span>
            <button
              onClick={refresh}
              className="p-2 rounded-lg hover:bg-slate-100 text-slate-500 transition-colors"
              aria-label="Refresh data"
            >
              <RefreshCw size={16} />
            </button>
            <button
              onClick={handleReset}
              className="p-2 rounded-lg hover:bg-red-50 text-slate-400 hover:text-red-500 transition-colors"
              aria-label="Reset experiment data"
            >
              <Trash2 size={16} />
            </button>
          </div>
        </div>
      </header>

      <div className="max-w-6xl mx-auto px-4 sm:px-6 py-8 space-y-8">
        {/* Summary cards */}
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
          <SummaryCard
            icon={<Users size={20} />}
            label="Total Visitors"
            value={totalVisitors.toLocaleString()}
            color="blue"
          />
          <SummaryCard
            icon={<Target size={20} />}
            label="Total Conversions"
            value={totalConversions.toLocaleString()}
            color="emerald"
          />
          <SummaryCard
            icon={<TrendingUp size={20} />}
            label="Overall Conv. Rate"
            value={`${overallRate}%`}
            color="violet"
          />
        </div>

        {/* Experiment status */}
        <div className="bg-white rounded-2xl border border-slate-200 shadow-sm overflow-hidden">
          <div className="px-6 py-4 border-b border-slate-100 flex items-center justify-between">
            <div>
              <h2 className="font-heading font-semibold text-slate-900">Variant Performance</h2>
              <p className="text-xs text-slate-500 mt-0.5">
                Experiment: <code className="bg-slate-100 px-1.5 py-0.5 rounded text-xs">{DEFAULT_EXPERIMENT.id}</code>
                {' '}&middot; Status: {DEFAULT_EXPERIMENT.active ? (
                  <span className="text-emerald-600 font-medium">Active</span>
                ) : (
                  <span className="text-slate-400 font-medium">Paused</span>
                )}
              </p>
            </div>
            {DEFAULT_EXPERIMENT.winner && (
              <span className="px-3 py-1 bg-emerald-100 text-emerald-700 text-xs font-medium rounded-full">
                Winner: Variant {DEFAULT_EXPERIMENT.winner}
              </span>
            )}
          </div>

          <div className="overflow-x-auto">
            <table className="w-full">
              <thead>
                <tr className="text-xs text-slate-500 uppercase tracking-wider">
                  <th className="px-6 py-3 text-left font-medium">Variant</th>
                  <th className="px-6 py-3 text-right font-medium">Visitors</th>
                  <th className="px-6 py-3 text-right font-medium">Conversions</th>
                  <th className="px-6 py-3 text-right font-medium">Conv. Rate</th>
                  <th className="px-6 py-3 text-right font-medium">vs Control (A)</th>
                  <th className="px-6 py-3 text-right font-medium">Significance</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {stats.map(stat => {
                  const isControl = stat.variant === 'A';
                  const lift = control && control.conversionRate > 0 && !isControl
                    ? ((stat.conversionRate - control.conversionRate) / control.conversionRate * 100)
                    : 0;
                  const pValue = !isControl && control
                    ? calculateSignificance(
                        control.visitors, control.conversions,
                        stat.visitors, stat.conversions,
                      )
                    : 1;
                  const isSignificant = pValue < 0.05;
                  const isBest = stat.variant === best?.variant && totalConversions > 0;

                  return (
                    <tr key={stat.variant} className={isBest ? 'bg-emerald-50/50' : ''}>
                      <td className="px-6 py-4">
                        <div className="flex items-center gap-3">
                          <span className={`w-8 h-8 rounded-lg flex items-center justify-center text-sm font-bold ${
                            stat.variant === 'A' ? 'bg-blue-100 text-blue-700' :
                            stat.variant === 'B' ? 'bg-amber-100 text-amber-700' :
                            'bg-violet-100 text-violet-700'
                          }`}>
                            {stat.variant}
                          </span>
                          <div>
                            <span className="text-sm font-medium text-slate-900">
                              Variant {stat.variant}
                            </span>
                            {isControl && (
                              <span className="ml-2 text-xs text-slate-400">(Control)</span>
                            )}
                            {isBest && (
                              <span className="ml-2 text-xs text-emerald-600 font-medium">Best</span>
                            )}
                          </div>
                        </div>
                      </td>
                      <td className="px-6 py-4 text-right text-sm text-slate-700 tabular-nums">
                        {stat.visitors.toLocaleString()}
                      </td>
                      <td className="px-6 py-4 text-right text-sm text-slate-700 tabular-nums">
                        {stat.conversions.toLocaleString()}
                      </td>
                      <td className="px-6 py-4 text-right text-sm font-medium text-slate-900 tabular-nums">
                        {(stat.conversionRate * 100).toFixed(2)}%
                      </td>
                      <td className="px-6 py-4 text-right text-sm tabular-nums">
                        {isControl ? (
                          <span className="text-slate-400">&mdash;</span>
                        ) : (
                          <span className={lift > 0 ? 'text-emerald-600' : lift < 0 ? 'text-red-500' : 'text-slate-400'}>
                            {lift > 0 ? '+' : ''}{lift.toFixed(1)}%
                          </span>
                        )}
                      </td>
                      <td className="px-6 py-4 text-right text-sm">
                        {isControl ? (
                          <span className="text-slate-400">&mdash;</span>
                        ) : stat.visitors < 30 ? (
                          <span className="text-slate-400 text-xs">Need more data</span>
                        ) : (
                          <span className={isSignificant ? 'text-emerald-600 font-medium' : 'text-amber-500'}>
                            {isSignificant ? 'Significant' : 'Not yet'} (p={pValue.toFixed(3)})
                          </span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          {totalVisitors < 100 && (
            <div className="px-6 py-4 bg-amber-50 border-t border-amber-100">
              <p className="text-xs text-amber-700">
                <strong>Note:</strong> You need at least 1,000 visitors per variant for reliable results at 95% confidence.
                Current total: {totalVisitors} visitors. Keep the test running.
              </p>
            </div>
          )}
        </div>

        {/* Visual bar chart */}
        <div className="bg-white rounded-2xl border border-slate-200 shadow-sm p-6">
          <h3 className="font-heading font-semibold text-slate-900 mb-4">Conversion Rate Comparison</h3>
          <div className="space-y-4">
            {stats.map(stat => {
              const maxRate = Math.max(...stats.map(s => s.conversionRate), 0.01);
              const barWidth = (stat.conversionRate / maxRate) * 100;
              return (
                <div key={stat.variant} className="flex items-center gap-4">
                  <span className="w-20 text-sm font-medium text-slate-700 flex-shrink-0">
                    Variant {stat.variant}
                  </span>
                  <div className="flex-1 bg-slate-100 rounded-full h-8 overflow-hidden">
                    <div
                      className={`h-full rounded-full transition-all duration-500 flex items-center px-3 ${
                        stat.variant === 'A' ? 'bg-blue-500' :
                        stat.variant === 'B' ? 'bg-amber-500' :
                        'bg-violet-500'
                      }`}
                      style={{ width: `${Math.max(barWidth, 2)}%` }}
                    >
                      {barWidth > 15 && (
                        <span className="text-xs font-medium text-white">
                          {(stat.conversionRate * 100).toFixed(1)}%
                        </span>
                      )}
                    </div>
                  </div>
                  {barWidth <= 15 && (
                    <span className="text-xs text-slate-500 w-12 text-right">
                      {(stat.conversionRate * 100).toFixed(1)}%
                    </span>
                  )}
                </div>
              );
            })}
          </div>
        </div>

        {/* Recent conversions */}
        <div className="bg-white rounded-2xl border border-slate-200 shadow-sm overflow-hidden">
          <div className="px-6 py-4 border-b border-slate-100">
            <h3 className="font-heading font-semibold text-slate-900">Recent Conversions</h3>
          </div>
          {conversions.length === 0 ? (
            <div className="px-6 py-8 text-center text-sm text-slate-400">
              No conversions recorded yet. Conversions are tracked when visitors submit a form.
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full">
                <thead>
                  <tr className="text-xs text-slate-500 uppercase tracking-wider">
                    <th className="px-6 py-3 text-left font-medium">Time</th>
                    <th className="px-6 py-3 text-left font-medium">Variant</th>
                    <th className="px-6 py-3 text-left font-medium">Event</th>
                    <th className="px-6 py-3 text-left font-medium">Page</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {conversions.map((c, i) => (
                    <tr key={i}>
                      <td className="px-6 py-3 text-sm text-slate-500 tabular-nums">
                        {new Date(c.timestamp).toLocaleString()}
                      </td>
                      <td className="px-6 py-3">
                        <span className={`inline-flex items-center px-2 py-0.5 rounded text-xs font-medium ${
                          c.variant === 'A' ? 'bg-blue-100 text-blue-700' :
                          c.variant === 'B' ? 'bg-amber-100 text-amber-700' :
                          'bg-violet-100 text-violet-700'
                        }`}>
                          {c.variant}
                        </span>
                      </td>
                      <td className="px-6 py-3 text-sm text-slate-700">{c.event}</td>
                      <td className="px-6 py-3 text-sm text-slate-500">{c.path}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        {/* Minimum sample size guide */}
        <div className="bg-slate-100 rounded-2xl p-6 text-sm text-slate-600 space-y-2">
          <h4 className="font-heading font-semibold text-slate-800">Statistical Significance Guide</h4>
          <ul className="list-disc list-inside space-y-1 text-xs">
            <li>Target at least <strong>1,000 visitors per variant</strong> for reliable results at 95% confidence</li>
            <li>Run tests for at least <strong>2 full business weeks</strong> to account for day-of-week patterns</li>
            <li>A p-value below <strong>0.05</strong> indicates statistical significance (95% confidence)</li>
            <li>Focus on lead quality downstream, not just conversion rate</li>
            <li>Do not stop the test early even if one variant looks promising</li>
          </ul>
        </div>
      </div>
    </div>
  );
}

function SummaryCard({
  icon,
  label,
  value,
  color,
}: {
  icon: React.ReactNode;
  label: string;
  value: string;
  color: 'blue' | 'emerald' | 'violet';
}) {
  const colors = {
    blue: 'bg-blue-50 text-blue-600',
    emerald: 'bg-emerald-50 text-emerald-600',
    violet: 'bg-violet-50 text-violet-600',
  };
  return (
    <div className="bg-white rounded-2xl border border-slate-200 shadow-sm p-5">
      <div className="flex items-center gap-3 mb-3">
        <div className={`w-9 h-9 rounded-xl flex items-center justify-center ${colors[color]}`}>
          {icon}
        </div>
        <span className="text-xs text-slate-500 font-medium uppercase tracking-wider">{label}</span>
      </div>
      <p className="text-2xl font-heading font-bold text-slate-900 tabular-nums">{value}</p>
    </div>
  );
}
