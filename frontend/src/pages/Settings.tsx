import { useEffect, useState, type FormEvent } from 'react';
import { cameras, type Camera } from '../lib/api';
import api from '../lib/api';

export default function Settings() {
  const [cameraList, setCameraList] = useState<Camera[]>([]);
  const [showAddCamera, setShowAddCamera] = useState(false);
  const [newCamera, setNewCamera] = useState({ name: '', source_type: 'usb', source_uri: '' });
  const [saveClips, setSaveClips] = useState(true);
  const [detectAll, setDetectAll] = useState(true);

  const fetchCameras = () => {
    cameras.list().then(({ data }) => setCameraList(data));
  };

  const fetchToggles = () => {
    api.get('/admin/toggles').then(({ data }) => {
      setSaveClips(data.save_clips);
      setDetectAll(data.detect_all);
    }).catch(() => {});
  };

  const toggleSaveClips = async () => {
    const newVal = !saveClips;
    await api.post(`/admin/toggle/save-clips?enabled=${newVal}`);
    setSaveClips(newVal);
  };

  const toggleDetectAll = async () => {
    const newVal = !detectAll;
    await api.post(`/admin/toggle/detect-all?enabled=${newVal}`);
    setDetectAll(newVal);
  };

  useEffect(() => { fetchCameras(); fetchToggles(); }, []);

  const handleAddCamera = async (e: FormEvent) => {
    e.preventDefault();
    await cameras.create(newCamera);
    setNewCamera({ name: '', source_type: 'usb', source_uri: '' });
    setShowAddCamera(false);
    fetchCameras();
  };

  return (
    <div className="space-y-6">
      <h1 className="text-2xl font-bold">Settings</h1>

      <div className="bg-gray-900 rounded-xl border border-gray-800 p-6">
        <div className="flex items-center justify-between mb-4">
          <h2 className="text-lg font-semibold">Cameras</h2>
          <button
            onClick={() => setShowAddCamera(!showAddCamera)}
            className="bg-blue-600 hover:bg-blue-700 text-white px-4 py-1.5 rounded-lg text-sm"
          >
            + Add Camera
          </button>
        </div>

        {showAddCamera && (
          <form onSubmit={handleAddCamera} className="bg-gray-800 rounded-lg p-4 mb-4 space-y-3">
            <div className="grid grid-cols-3 gap-3">
              <div>
                <label className="block text-sm text-gray-400 mb-1">Name</label>
                <input
                  type="text"
                  value={newCamera.name}
                  onChange={(e) => setNewCamera({ ...newCamera, name: e.target.value })}
                  placeholder="Front Door"
                  className="w-full bg-gray-700 border border-gray-600 rounded px-3 py-1.5 text-white text-sm"
                  required
                />
              </div>
              <div>
                <label className="block text-sm text-gray-400 mb-1">Type</label>
                <select
                  value={newCamera.source_type}
                  onChange={(e) => setNewCamera({ ...newCamera, source_type: e.target.value })}
                  className="w-full bg-gray-700 border border-gray-600 rounded px-3 py-1.5 text-white text-sm"
                >
                  <option value="usb">USB</option>
                  <option value="csi">CSI</option>
                  <option value="rtsp">RTSP</option>
                </select>
              </div>
              <div>
                <label className="block text-sm text-gray-400 mb-1">Source URI</label>
                <input
                  type="text"
                  value={newCamera.source_uri}
                  onChange={(e) => setNewCamera({ ...newCamera, source_uri: e.target.value })}
                  placeholder="/dev/video0"
                  className="w-full bg-gray-700 border border-gray-600 rounded px-3 py-1.5 text-white text-sm"
                  required
                />
              </div>
            </div>
            <div className="flex gap-2 justify-end">
              <button
                type="button"
                onClick={() => setShowAddCamera(false)}
                className="px-4 py-1.5 text-sm text-gray-400 hover:text-white"
              >
                Cancel
              </button>
              <button
                type="submit"
                className="bg-green-600 hover:bg-green-700 text-white px-4 py-1.5 rounded text-sm"
              >
                Save
              </button>
            </div>
          </form>
        )}

        {cameraList.length === 0 ? (
          <p className="text-gray-500">No cameras configured</p>
        ) : (
          <div className="space-y-2">
            {cameraList.map((cam) => (
              <div key={cam.id} className="bg-gray-800 rounded-lg p-3 flex items-center justify-between">
                <div>
                  <span className="font-medium">{cam.name}</span>
                  <span className="text-gray-500 text-sm ml-3">
                    {cam.source_type} | {cam.source_uri} | {cam.resolution}
                  </span>
                </div>
                <div className="flex items-center gap-3">
                  <span className={`text-xs px-2 py-0.5 rounded-full ${
                    cam.is_enabled
                      ? 'bg-green-900/50 text-green-400'
                      : 'bg-gray-700 text-gray-500'
                  }`}>
                    {cam.is_enabled ? 'Enabled' : 'Disabled'}
                  </span>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      <div className="bg-gray-900 rounded-xl border border-gray-800 p-6">
        <h2 className="text-lg font-semibold mb-4">Pipeline Controls</h2>
        <div className="space-y-3">
          <div className="flex items-center justify-between bg-gray-800 rounded-lg p-4">
            <div>
              <span className="font-medium">Save Alert Clips</span>
              <p className="text-gray-500 text-sm">Record 30-second video clips when alerts fire</p>
            </div>
            <button
              onClick={toggleSaveClips}
              className={`w-12 h-6 rounded-full transition-colors relative ${
                saveClips ? 'bg-blue-600' : 'bg-gray-600'
              }`}
            >
              <span className={`absolute top-0.5 w-5 h-5 rounded-full bg-white transition-transform ${
                saveClips ? 'left-6' : 'left-0.5'
              }`} />
            </button>
          </div>
          <div className="flex items-center justify-between bg-gray-800 rounded-lg p-4">
            <div>
              <span className="font-medium">Detect All Objects</span>
              <p className="text-gray-500 text-sm">Alert on any person/vehicle even without zones configured</p>
            </div>
            <button
              onClick={toggleDetectAll}
              className={`w-12 h-6 rounded-full transition-colors relative ${
                detectAll ? 'bg-blue-600' : 'bg-gray-600'
              }`}
            >
              <span className={`absolute top-0.5 w-5 h-5 rounded-full bg-white transition-transform ${
                detectAll ? 'left-6' : 'left-0.5'
              }`} />
            </button>
          </div>
        </div>
      </div>

      <div className="bg-gray-900 rounded-xl border border-gray-800 p-6">
        <h2 className="text-lg font-semibold mb-4">Notification Channels</h2>
        <div className="grid grid-cols-2 gap-4">
          {['Email (SMTP)', 'SMS (Twilio)', 'WhatsApp', 'Telegram'].map((channel) => (
            <div key={channel} className="bg-gray-800 rounded-lg p-4">
              <div className="flex items-center justify-between">
                <span className="font-medium">{channel}</span>
                <span className="text-xs bg-gray-700 text-gray-400 px-2 py-0.5 rounded-full">
                  Not configured
                </span>
              </div>
              <p className="text-gray-500 text-sm mt-2">
                Configure credentials in sentinel.yaml or via environment variables
              </p>
            </div>
          ))}
        </div>
      </div>

      <div className="bg-gray-900 rounded-xl border border-gray-800 p-6">
        <h2 className="text-lg font-semibold mb-4">About</h2>
        <div className="text-sm text-gray-400 space-y-1">
          <p>Sentinel AI v0.1.0</p>
          <p>NVIDIA Jetson Orin Nano 8GB</p>
          <p>Edge AI Surveillance & Business Analytics</p>
        </div>
      </div>
    </div>
  );
}
