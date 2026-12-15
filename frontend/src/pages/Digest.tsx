import { useCallback, useEffect, useState } from 'react';
import { FileText, AlertTriangle, Clock, Video, RefreshCw } from 'lucide-react';
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/Card';
import { Badge } from '@/components/ui/Badge';
import StageBadge from '@/components/patterns/StageBadge';
import { StatCard } from '@/components/ui/StatCard';
import {
  formatAlertTypeLabel,
  isPatternAlertType,
  patternKeyFromAlertType,
  stageForPattern,
} from '@/lib/patterns';
import { digest as digestApi, type DigestData } from '@/lib/api';

export default function Digest() {
  const [data, setData] = useState<DigestData | null>(null);
  const [hours, setHours] = useState(24);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [textPreview, setTextPreview] = useState('');

  const loadDigest = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [digestRes, textRes] = await Promise.all([
        digestApi.get(hours),
        digestApi.previewText(hours).catch(() => ({ data: { text: '' } })),
      ]);
      setData(digestRes.data);
      setTextPreview(textRes.data.text);
    } catch {
      setError('Could not load the daily digest summary. Refresh to try again.');
    } finally {
      setLoading(false);
    }
  }, [hours]);

  useEffect(() => {
    const task = setTimeout(() => void loadDigest(), 0);
    return () => clearTimeout(task);
  }, [loadDigest]);

  const severityColor = (sev: string) => ({
    critical: 'text-red-400', high: 'text-orange-400', medium: 'text-yellow-400', low: 'text-blue-400',
  }[sev] || 'text-slate-400');

  if (loading) {
    return (
      <div className="space-y-6 animate-fade-in">
        <h1 className="text-2xl font-bold text-white">Daily Digest</h1>
        <p className="text-sm text-slate-400">Generating report...</p>
      </div>
    );
  }

  if (!data) {
    return (
      <div className="space-y-6 animate-fade-in">
        <h1 className="text-2xl font-bold text-white">Daily Digest</h1>
        <div
          role="alert"
          className="rounded-lg border border-red-500/30 bg-red-500/10 px-4 py-3 text-sm text-red-300 flex items-center justify-between gap-3"
        >
          <span>{error ?? 'Daily digest data is currently unavailable.'}</span>
          <button type="button" onClick={() => void loadDigest()} className="btn-secondary text-xs py-1 px-2.5">
            Retry
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-6 animate-fade-in">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold text-white">Daily Digest</h1>
          <p className="text-sm text-slate-400 mt-1">Automated activity summary</p>
        </div>
        <div className="flex items-center gap-3">
          <select
            value={hours}
            onChange={e => setHours(Number(e.target.value))}
            className="bg-slate-800 text-slate-200 rounded-lg px-3 py-2 text-sm border border-slate-700"
          >
            <option value={12}>Last 12 hours</option>
            <option value={24}>Last 24 hours</option>
            <option value={48}>Last 48 hours</option>
            <option value={168}>Last 7 days</option>
          </select>
          <button
            type="button"
            aria-label="Refresh digest"
            onClick={() => void loadDigest()}
            className="p-2 rounded-lg bg-slate-700 hover:bg-slate-600 transition-colors"
          >
            <RefreshCw className="w-4 h-4 text-slate-300" aria-hidden="true" />
          </button>
        </div>
      </div>

      {error && (
        <div
          role="alert"
          className="rounded-lg border border-red-500/30 bg-red-500/10 px-4 py-3 text-sm text-red-300 flex items-center gap-2"
        >
          <AlertTriangle className="w-4 h-4 shrink-0" aria-hidden="true" />
          <span>{error}</span>
        </div>
      )}

      {/* Summary Cards */}
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
        <StatCard
          title="Total Alerts"
          value={data.total_alerts}
          icon={AlertTriangle}
          color="amber"
        />
        <StatCard
          title="Unreviewed"
          value={data.unreviewed_alerts}
          icon={FileText}
          color="red"
        />
        <StatCard
          title="Cameras Active"
          value={data.total_cameras}
          icon={Video}
          color="emerald"
        />
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
        {/* By Severity */}
        <Card variant="glass">
          <CardHeader>
            <CardTitle>Alerts by Severity</CardTitle>
          </CardHeader>
          <CardContent>
            {Object.entries(data.alerts_by_severity).length === 0 ? (
              <p className="text-slate-500 text-sm text-center py-8">No alerts in this period</p>
            ) : (
              <div className="space-y-3">
                {Object.entries(data.alerts_by_severity)
                  .sort(([, a], [, b]) => b - a)
                  .map(([sev, count]) => (
                    <div key={sev} className="flex items-center justify-between">
                      <div className="flex items-center gap-2">
                        <Badge variant={sev as 'critical' | 'high' | 'medium' | 'low'}>{sev}</Badge>
                      </div>
                      <span className={`text-lg font-semibold ${severityColor(sev)}`}>{count}</span>
                    </div>
                  ))}
              </div>
            )}
          </CardContent>
        </Card>

        {/* By Type */}
        <Card variant="glass">
          <CardHeader>
            <CardTitle>Alerts by Type</CardTitle>
          </CardHeader>
          <CardContent>
            {Object.entries(data.alerts_by_type).length === 0 ? (
              <p className="text-slate-500 text-sm text-center py-8">No alerts in this period</p>
            ) : (
              <div className="space-y-2">
                {Object.entries(data.alerts_by_type)
                  .sort(([, a], [, b]) => b - a)
                  .map(([type, count]) => {
                    const isPattern = isPatternAlertType(type);
                    const patStage = isPattern
                      ? stageForPattern(patternKeyFromAlertType(type))
                      : null;
                    return (
                      <div key={type} className="flex items-center justify-between py-1 gap-2">
                        <div className="flex flex-wrap items-center gap-2 min-w-0">
                          <span className="text-sm text-slate-300 truncate">
                            {formatAlertTypeLabel(type)}
                          </span>
                          {patStage && <StageBadge stage={patStage} size="xs" />}
                        </div>
                        <span className="text-sm font-medium text-slate-200">{count}</span>
                      </div>
                    );
                  })}
              </div>
            )}
          </CardContent>
        </Card>
      </div>

      {/* Busiest Hour */}
      {data.busiest_hour && (
        <Card variant="glass">
          <CardContent>
            <div className="flex items-center gap-4 py-2">
              <div className="p-3 rounded-lg bg-emerald-500/10">
                <Clock className="w-6 h-6 text-emerald-400" />
              </div>
              <div>
                <p className="text-sm text-slate-400">Busiest Hour</p>
                <p className="text-lg font-semibold text-slate-200">
                  {data.busiest_hour.hour.toString().padStart(2, '0')}:00 – {(data.busiest_hour.hour + 1).toString().padStart(2, '0')}:00
                </p>
                <p className="text-xs text-slate-500">{data.busiest_hour.count} alerts during this hour</p>
              </div>
            </div>
          </CardContent>
        </Card>
      )}

      {/* Text Preview */}
      <Card variant="glass">
        <CardHeader>
          <CardTitle>Notification Preview</CardTitle>
        </CardHeader>
        <CardContent>
          <pre className="text-xs text-slate-400 whitespace-pre-wrap font-mono bg-slate-900/50 rounded-lg p-4 max-h-64 overflow-y-auto">
            {textPreview}
          </pre>
        </CardContent>
      </Card>
    </div>
  );
}
