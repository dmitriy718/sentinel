import { useEffect, useRef, useState } from 'react';
import { Pause, Play, Terminal } from 'lucide-react';
import { cn } from '@/lib/utils';
import { inferenceTrace, type TraceEntry, type TraceResponse, type TraceStage } from '@/lib/api';

const MAX_LINES = 400;
const POLL_MS = 700;

const STAGE_STYLE: Record<TraceStage, string> = {
  system: 'text-slate-400',
  detect: 'text-emerald-300',
  track: 'text-sky-300',
  rule: 'text-amber-300',
  alert: 'text-red-400 font-semibold',
  face: 'text-fuchsia-300',
  pattern: 'text-orange-300',
};

function timeOf(ts: string | null): string {
  if (!ts) return '--:--:--.---';
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return '--:--:--.---';
  return `${d.toLocaleTimeString([], { hour12: false })}.${String(d.getMilliseconds()).padStart(3, '0')}`;
}

/**
 * Terminal-style live log of what Sentinel's models actually reported for one
 * camera: detector output, tracker changes, rule decisions and alerts. Read-only.
 */
export default function InferenceTracePanel({ cameraId, className }: { cameraId: number; className?: string }) {
  const [lines, setLines] = useState<TraceEntry[]>([]);
  const [meta, setMeta] = useState<Pick<TraceResponse, 'inference' | 'models'> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [paused, setPaused] = useState(false);
  const cursorRef = useRef<string | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const stickRef = useRef(true);

  useEffect(() => {
    if (paused) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      try {
        const { data } = await inferenceTrace.get(cameraId, cursorRef.current);
        if (!active) return;
        setError(null);
        setMeta({ inference: data.inference, models: data.models });
        if (data.entries.length > 0) {
          cursorRef.current = data.cursor;
          setLines((prev) => [...prev, ...data.entries].slice(-MAX_LINES));
        }
      } catch {
        if (active) setError('Trace unavailable. Retrying…');
      }
      if (active) timer = setTimeout(poll, POLL_MS);
    };
    void poll();
    return () => {
      active = false;
      if (timer) clearTimeout(timer);
    };
  }, [cameraId, paused]);

  useEffect(() => {
    const el = scrollRef.current;
    if (el && stickRef.current) el.scrollTop = el.scrollHeight;
  }, [lines]);

  const onScroll = () => {
    const el = scrollRef.current;
    if (!el) return;
    stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
  };

  const running = meta?.inference.state === 'running';

  return (
    <section
      aria-label="Live model trace"
      className={cn('flex flex-col rounded-xl border border-slate-700/70 bg-black/90 font-mono text-[11px] leading-relaxed', className)}
    >
      <header className="flex items-center justify-between gap-2 border-b border-slate-700/70 px-3 py-2">
        <div className="flex min-w-0 items-center gap-2 text-slate-300">
          <Terminal className="h-3.5 w-3.5 text-emerald-400" aria-hidden />
          <span className="whitespace-nowrap font-semibold tracking-wide">model trace</span>
          <span className={cn('h-1.5 w-1.5 shrink-0 rounded-full', running ? 'bg-emerald-400 animate-pulse' : 'bg-slate-500')} />
          <span className="truncate text-slate-500" title={meta?.inference.device ?? undefined}>{meta?.inference.device ?? (meta ? meta.inference.state : 'connecting')}</span>
        </div>
        <button
          type="button"
          onClick={() => setPaused((p) => !p)}
          className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-200"
          aria-label={paused ? 'Resume trace' : 'Pause trace'}
          title={paused ? 'Resume' : 'Pause'}
        >
          {paused ? <Play className="h-3.5 w-3.5" /> : <Pause className="h-3.5 w-3.5" />}
        </button>
      </header>

      {meta && (
        <div className="flex flex-wrap gap-x-3 gap-y-1 border-b border-slate-800 px-3 py-1.5 text-[10px]">
          {meta.models.map((m) => (
            <span key={m.stage} className={m.available ? STAGE_STYLE[m.stage] : 'text-slate-600'}>
              {m.available ? '●' : '○'} {m.name}
              {!m.available && ' (not running)'}
            </span>
          ))}
        </div>
      )}

      <div
        ref={scrollRef}
        onScroll={onScroll}
        role="log"
        aria-live="off"
        className="min-h-0 flex-1 overflow-y-auto px-3 py-2"
      >
        {lines.length === 0 && (
          <p className="text-slate-500">
            {error ?? (running ? 'Waiting for the models to report…' : 'Waiting for inference to start…')}
          </p>
        )}
        {lines.map((line) => (
          <div key={line.id} className="whitespace-pre-wrap break-words">
            <span className="text-slate-600">{timeOf(line.ts)} </span>
            <span className="text-slate-500">[{line.stage.padEnd(6, ' ')}] </span>
            <span className={STAGE_STYLE[line.stage] ?? 'text-slate-300'}>{line.message}</span>
          </div>
        ))}
        {error && lines.length > 0 && <p className="text-amber-400">{error}</p>}
        {!paused && <span className="inline-block h-3 w-1.5 animate-pulse bg-emerald-400/80 align-middle" />}
      </div>
    </section>
  );
}
