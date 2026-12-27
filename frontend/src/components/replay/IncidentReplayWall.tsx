/**
 * Synchronized Multi-Camera Historical Incident Replay Wall (F4.19).
 */
import React, { useEffect, useId, useState } from 'react';

export interface ReplayTimelineEvent {
  alert_id: number;
  camera_id: number | null;
  alert_type: string;
  severity: string;
  offset_s: number;
}

export interface IncidentReplayWallProps {
  title: string;
  cameraIds: readonly number[];
  durationS: number;
  events: readonly ReplayTimelineEvent[];
}

export const IncidentReplayWall: React.FC<IncidentReplayWallProps> = ({
  title,
  cameraIds,
  durationS,
  events,
}) => {
  const scrubberId = useId();
  const maxDurationS = Math.max(1, durationS);
  const [cursorS, setCursorS] = useState(0);
  const [speed, setSpeed] = useState<0.5 | 1 | 2>(1);
  const [playing, setPlaying] = useState(false);

  useEffect(() => {
    if (!playing) return;
    const stepMs = 250;
    const timer = window.setInterval(() => {
      setCursorS((prev) => {
        const next = prev + (stepMs / 1000) * speed;
        if (next >= maxDurationS) {
          setPlaying(false);
          return maxDurationS;
        }
        return next;
      });
    }, stepMs);
    return () => window.clearInterval(timer);
  }, [playing, speed, maxDurationS]);

  const activeEvents = events.filter((ev) => Math.abs(ev.offset_s - cursorS) <= 2.0);

  return (
    <section
      className="space-y-4 rounded-xl border border-slate-800 bg-slate-950/70 p-4"
      aria-label={`Replay wall for ${title}`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-white">{title}</h3>
          <p className="text-xs text-slate-400">
            {cameraIds.length} synced camera feeds · {events.length} markers
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => setPlaying((p) => !p)}
            className="rounded-md border border-slate-700 bg-slate-900 px-3 py-1 text-xs font-medium text-white"
          >
            {playing ? 'Pause' : 'Play'}
          </button>
          {([0.5, 1, 2] as const).map((rate) => (
            <button
              key={rate}
              type="button"
              onClick={() => setSpeed(rate)}
              className={`rounded-md border px-2 py-1 text-xs ${
                speed === rate
                  ? 'border-sky-400 bg-sky-500/20 text-sky-200'
                  : 'border-slate-800 text-slate-400'
              }`}
            >
              {rate}x
            </button>
          ))}
        </div>
      </div>

      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {cameraIds.map((camId) => {
          const camEvent = activeEvents.find((e) => e.camera_id === camId);
          return (
            <div
              key={camId}
              className={`rounded-lg border p-3 ${
                camEvent ? 'border-amber-400/70 bg-amber-950/20' : 'border-slate-800 bg-slate-900/60'
              }`}
            >
              <div className="flex items-center justify-between text-xs">
                <span className="font-medium text-slate-200">Camera #{camId}</span>
                <span className="tabular-nums text-slate-400">{cursorS.toFixed(1)}s</span>
              </div>
              <p className="mt-2 text-xs text-slate-400">
                {camEvent ? `${camEvent.alert_type} (${camEvent.severity})` : 'Calm baseline window'}
              </p>
            </div>
          );
        })}
      </div>

      <div className="space-y-1">
        <label htmlFor={scrubberId} className="sr-only">
          Incident replay timeline position
        </label>
        <input
          id={scrubberId}
          type="range"
          min={0}
          max={maxDurationS}
          step={0.5}
          value={cursorS}
          onChange={(e) => setCursorS(Number(e.target.value))}
          className="w-full accent-sky-400"
        />
        <div className="flex justify-between text-[11px] tabular-nums text-slate-500">
          <span>0.0s</span>
          <span>Cursor {cursorS.toFixed(1)}s ({speed}x)</span>
          <span>{durationS.toFixed(1)}s</span>
        </div>
      </div>
    </section>
  );
};
