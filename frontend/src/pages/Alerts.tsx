import { useEffect, useState } from 'react';
import { alerts as alertsApi, type Alert } from '../lib/api';

const severityColors: Record<string, string> = {
  critical: 'bg-red-900/50 text-red-400 border-red-800',
  high: 'bg-orange-900/50 text-orange-400 border-orange-800',
  medium: 'bg-yellow-900/50 text-yellow-400 border-yellow-800',
  low: 'bg-blue-900/50 text-blue-400 border-blue-800',
  info: 'bg-gray-800 text-gray-400 border-gray-700',
};

const statusColors: Record<string, string> = {
  new: 'bg-blue-600',
  reviewed: 'bg-gray-600',
  false_positive: 'bg-yellow-600',
  escalated: 'bg-red-600',
};

export default function Alerts() {
  const [alertList, setAlertList] = useState<Alert[]>([]);
  const [selectedAlert, setSelectedAlert] = useState<Alert | null>(null);
  const [filter, setFilter] = useState<string>('');
  const [loading, setLoading] = useState(true);

  const fetchAlerts = () => {
    setLoading(true);
    const params: { severity?: string } = {};
    if (filter) params.severity = filter;
    alertsApi.list(params).then(({ data }) => {
      setAlertList(data);
      setLoading(false);
    });
  };

  useEffect(() => { fetchAlerts(); }, [filter]);

  const handleStatusUpdate = async (alertId: number, status: string) => {
    await alertsApi.updateStatus(alertId, status);
    fetchAlerts();
    if (selectedAlert?.id === alertId) {
      setSelectedAlert({ ...selectedAlert, status });
    }
  };

  return (
    <div>
      <div className="flex items-center justify-between mb-6">
        <h1 className="text-2xl font-bold">Alerts & Clips</h1>
        <div className="flex gap-2">
          {['', 'critical', 'high', 'medium', 'low'].map((sev) => (
            <button
              key={sev}
              onClick={() => setFilter(sev)}
              className={`px-3 py-1.5 rounded-lg text-sm transition-colors ${
                filter === sev
                  ? 'bg-blue-600 text-white'
                  : 'bg-gray-800 text-gray-400 hover:text-white'
              }`}
            >
              {sev || 'All'}
            </button>
          ))}
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
        <div className="lg:col-span-2 space-y-3">
          {loading ? (
            <div className="text-center py-8 text-gray-500">Loading alerts...</div>
          ) : alertList.length === 0 ? (
            <div className="bg-gray-900 rounded-xl border border-gray-800 p-12 text-center">
              <p className="text-gray-500">No alerts found</p>
            </div>
          ) : (
            alertList.map((alert) => (
              <div
                key={alert.id}
                onClick={() => {
                  alertsApi.get(alert.id).then(({ data }) => setSelectedAlert(data));
                }}
                className={`bg-gray-900 rounded-xl border p-4 cursor-pointer transition-colors ${
                  selectedAlert?.id === alert.id
                    ? 'border-blue-500'
                    : 'border-gray-800 hover:border-gray-700'
                }`}
              >
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-3">
                    <span className={`text-xs px-2 py-0.5 rounded-full border ${
                      severityColors[alert.severity] || severityColors.info
                    }`}>
                      {alert.severity.toUpperCase()}
                    </span>
                    <span className="font-medium">
                      {alert.alert_type.replace('_', ' ')}
                    </span>
                    <span className="text-gray-500 text-sm">
                      Camera {alert.camera_id}
                    </span>
                  </div>
                  <div className="flex items-center gap-3">
                    <span className={`w-2 h-2 rounded-full ${statusColors[alert.status]}`} />
                    <span className="text-gray-500 text-sm">
                      {new Date(alert.created_at).toLocaleString()}
                    </span>
                  </div>
                </div>
                <div className="mt-2 text-sm text-gray-400">
                  Confidence: {(alert.confidence * 100).toFixed(0)}%
                  {alert.status !== 'new' && (
                    <span className="ml-2 text-gray-500">({alert.status})</span>
                  )}
                </div>
              </div>
            ))
          )}
        </div>

        <div>
          {selectedAlert ? (
            <div className="bg-gray-900 rounded-xl border border-gray-800 overflow-hidden sticky top-6">
              <div className="aspect-video bg-gray-800 flex items-center justify-center">
                {selectedAlert.clip_path ? (
                  <video
                    src={`/clips/${selectedAlert.clip_path?.split('/clips/')[1] || ''}`}
                    controls
                    className="w-full h-full object-contain"
                  />
                ) : (
                  <p className="text-gray-500">No clip available</p>
                )}
              </div>
              <div className="p-4 space-y-3">
                <h3 className="font-medium text-lg">
                  {selectedAlert.alert_type.replace('_', ' ')}
                </h3>
                <div className="grid grid-cols-2 gap-2 text-sm">
                  <div className="text-gray-400">Severity</div>
                  <div>{selectedAlert.severity}</div>
                  <div className="text-gray-400">Confidence</div>
                  <div>{(selectedAlert.confidence * 100).toFixed(0)}%</div>
                  <div className="text-gray-400">Status</div>
                  <div>{selectedAlert.status}</div>
                  <div className="text-gray-400">Camera</div>
                  <div>{selectedAlert.camera_id}</div>
                </div>
                <div className="flex gap-2 pt-2">
                  <button
                    onClick={() => handleStatusUpdate(selectedAlert.id, 'reviewed')}
                    className="flex-1 bg-gray-800 hover:bg-gray-700 text-sm py-1.5 rounded-lg"
                  >
                    Mark Reviewed
                  </button>
                  <button
                    onClick={() => handleStatusUpdate(selectedAlert.id, 'false_positive')}
                    className="flex-1 bg-yellow-900/30 hover:bg-yellow-900/50 text-yellow-400 text-sm py-1.5 rounded-lg"
                  >
                    False Positive
                  </button>
                </div>
              </div>
            </div>
          ) : (
            <div className="bg-gray-900 rounded-xl border border-gray-800 p-8 text-center">
              <p className="text-gray-500">Select an alert to view details</p>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
