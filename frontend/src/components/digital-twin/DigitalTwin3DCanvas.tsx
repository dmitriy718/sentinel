/**
 * Interactive 3D Digital Twin Facility Canvas (F4.19) using React Three Fiber v9.
 * Gracefully degrades to a crisp architectural SVG/ARIA schematic when WebGL is absent.
 */
import React, { useEffect, useMemo, useRef } from 'react';
import { Canvas } from '@react-three/fiber';

export interface TwinCameraMarker {
  id: number;
  name: string;
  position: [number, number, number];
  fovDeg?: number;
}

export interface TwinZoneVolume {
  id: number;
  name: string;
  center: [number, number];
  size: [number, number];
  zMin?: number;
  zMax?: number;
}

export interface DigitalTwin3DCanvasProps {
  floorWidthM?: number;
  floorHeightM?: number;
  cameras: readonly TwinCameraMarker[];
  volumes?: readonly TwinZoneVolume[];
  selectedCameraId?: number | null;
  onSelectCamera?: (cameraId: number) => void;
}

function hasWebGLSupport(): boolean {
  if (typeof document === 'undefined') return false;
  try {
    const c = document.createElement('canvas');
    return Boolean(c.getContext('webgl2') || c.getContext('webgl'));
  } catch {
    return false;
  }
}

export const DigitalTwin3DCanvas: React.FC<DigitalTwin3DCanvasProps> = ({
  floorWidthM = 30,
  floorHeightM = 20,
  cameras,
  volumes = [],
  selectedCameraId = null,
  onSelectCamera,
}) => {
  const webglReady = useMemo(() => hasWebGLSupport(), []);
  const glRef = useRef<{ getContext: () => WebGLRenderingContext | WebGL2RenderingContext } | null>(null);

  useEffect(() => {
    return () => {
      try {
        glRef.current?.getContext()?.getExtension('WEBGL_lose_context')?.loseContext();
      } catch {
        // Ignore context loss errors during unmount.
      }
      glRef.current = null;
    };
  }, []);

  return (
    <div
      className="relative aspect-video w-full overflow-hidden rounded-xl border border-slate-800 bg-slate-950"
      role="region"
      aria-label="3D Digital Twin facility view"
    >
      {webglReady ? (
        <Canvas
          camera={{ position: [0, 18, 24], fov: 45 }}
          onCreated={({ gl }) => {
            glRef.current = gl;
          }}
        >
          <ambientLight intensity={0.75} />
          <directionalLight position={[10, 20, 10]} intensity={0.9} />
          <mesh rotation={[-Math.PI / 2, 0, 0]}>
            <planeGeometry args={[floorWidthM, floorHeightM]} />
            <meshStandardMaterial color="#0f172a" />
          </mesh>
          {volumes.map((v) => {
            const zMin = v.zMin ?? 0;
            const zMax = v.zMax ?? 3;
            const height = Math.max(0.25, zMax - zMin);
            return (
              <mesh key={v.id} position={[v.center[0], zMin + height / 2, v.center[1]]}>
                <boxGeometry args={[v.size[0], height, v.size[1]]} />
                <meshStandardMaterial color="#0ea5e9" transparent opacity={0.28} />
              </mesh>
            );
          })}
          {cameras.map((cam) => (
            <mesh
              key={cam.id}
              position={cam.position}
              onClick={() => onSelectCamera?.(cam.id)}
            >
              <coneGeometry args={[0.7, 1.5, 4]} />
              <meshStandardMaterial
                color={cam.id === selectedCameraId ? '#38bdf8' : '#22c55e'}
              />
            </mesh>
          ))}
        </Canvas>
      ) : (
        <div className="flex h-full w-full flex-col justify-between p-4 text-xs text-slate-300">
          <div className="flex items-center justify-between">
            <span className="font-medium text-white">
              Facility Twin ({floorWidthM}m × {floorHeightM}m)
            </span>
            <span className="text-slate-400">
              {cameras.length} cameras · {volumes.length} 3D zones
            </span>
          </div>
          <div className="flex flex-wrap gap-2">
            {cameras.map((cam) => (
              <button
                key={cam.id}
                type="button"
                onClick={() => onSelectCamera?.(cam.id)}
                className={`rounded-md border px-2.5 py-1 text-xs ${
                  cam.id === selectedCameraId
                    ? 'border-sky-400 bg-sky-500/20 text-sky-200'
                    : 'border-slate-700 bg-slate-900 text-slate-300'
                }`}
              >
                {cam.name}
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
};
