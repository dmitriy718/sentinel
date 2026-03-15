import { useEffect, useState } from 'react';
import { cameras, type Camera } from '../lib/api';

export default function LiveView() {
  const [cameraList, setCameraList] = useState<Camera[]>([]);
  const [selected, setSelected] = useState<number | null>(null);
  const [streamErrors, setStreamErrors] = useState<Record<number, boolean>>({});

  useEffect(() => {
    cameras.list().then(({ data }) => {
      setCameraList(data);
      if (data.length > 0) setSelected(data[0].id);
    });
  }, []);

  return (
    <div>
      <div className="flex items-center justify-between mb-6">
        <h1 className="text-2xl font-bold">Live View</h1>
        <div className="flex gap-2">
          {cameraList.map((cam) => (
            <button
              key={cam.id}
              onClick={() => setSelected(cam.id)}
              className={`px-3 py-1.5 rounded-lg text-sm font-medium transition-colors ${
                selected === cam.id
                  ? 'bg-blue-600 text-white'
                  : 'bg-gray-800 text-gray-400 hover:text-white'
              }`}
            >
              <span className={`inline-block w-2 h-2 rounded-full mr-2 ${
                !streamErrors[cam.id] ? 'bg-green-400' : 'bg-red-400'
              }`} />
              {cam.name}
            </button>
          ))}
        </div>
      </div>

      {cameraList.length === 0 ? (
        <div className="bg-gray-900 rounded-xl border border-gray-800 p-16 text-center">
          <p className="text-gray-500 text-lg">No cameras configured</p>
          <p className="text-gray-600 text-sm mt-2">
            Add cameras in Settings to start live viewing
          </p>
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          {cameraList.map((cam) => (
            <div
              key={cam.id}
              className={`bg-gray-900 rounded-xl border overflow-hidden cursor-pointer ${
                selected === cam.id ? 'border-blue-500' : 'border-gray-800'
              }`}
              onClick={() => setSelected(cam.id)}
            >
              <div className="aspect-video bg-gray-800 flex items-center justify-center relative">
                {streamErrors[cam.id] ? (
                  <div className="text-center">
                    <p className="text-gray-500">Stream unavailable</p>
                    <p className="text-gray-600 text-sm mt-1">
                      Pipeline may not be running for this camera
                    </p>
                  </div>
                ) : (
                  <img
                    src={`/api/stream/${cam.id}?token=${localStorage.getItem('token') || ''}`}
                    alt={`${cam.name} live feed`}
                    className="w-full h-full object-contain"
                    onError={() => setStreamErrors(prev => ({ ...prev, [cam.id]: true }))}
                  />
                )}
              </div>
              <div className="px-4 py-3 flex items-center justify-between">
                <div>
                  <span className="font-medium">{cam.name}</span>
                  <span className="text-gray-500 text-sm ml-2">
                    {cam.resolution} @ {cam.fps}fps
                  </span>
                </div>
                <span className={`text-xs px-2 py-0.5 rounded-full ${
                  !streamErrors[cam.id]
                    ? 'bg-green-900/50 text-green-400'
                    : 'bg-red-900/50 text-red-400'
                }`}>
                  {!streamErrors[cam.id] ? 'Live' : 'Offline'}
                </span>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
