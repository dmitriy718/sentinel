import { useEffect, useMemo, useRef, useState } from 'react';
import { Pause, Play, Terminal } from 'lucide-react';
import { cn } from '@/lib/utils';
import { inferenceTrace, type TraceEntry, type TraceResponse, type TraceStage } from '@/lib/api';
import { trackColor } from '@/lib/live/overlayMath';
import { LIVE_COPY, STAGE_LABELS } from '@/lib/live/copy';
import { useLiveLink } from '@/components/live/liveLinkContext';
import IdentityCard from '@/components/live/IdentityCard';

const MAX_LINES = 400;
const POLL_MS = 700;
const FILTER_STAGES: TraceStage[] = ['detect', 'track', 'rule', 'face', 'alert', 'pattern'];
/** Alert and face lines appear instantly; others type in at ~1 frame per 8 characters. */
const INSTANT_STAGES = new Set<TraceStage>(['alert', 'face']);
const CHARS_PER_FRAME = 8;
const MAX_TYPE_MS = 400;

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

function trackOf(entry: TraceEntry): number | null {
  if (entry.stage === 'pattern') return null;
  const value = entry.data?.track;
  return typeof value === 'number' && Number.isInteger(value) ? value : null;
}

function lineStageStyle(entry: TraceEntry): string {
  if (entry.stage === 'pattern' && (entry.data?.pattern === 'person_down' || entry.data?.stage === 'welfare')) {
    return 'text-teal-300';
  }
  return STAGE_STYLE[entry.stage] ?? 'text-slate-300';
}

/** Reveals `text` progressively; renders it whole when `animate` is false. */
function TypedText({ text, animate }: { text: string; animate: boolean }) {
  const [shown, setShown] = useState(animate ? 0 : text.length);
  useEffect(() => {
    if (!animate) return;
    const frames = Math.ceil(text.length / CHARS_PER_FRAME);
    const total = Math.min(MAX_TYPE_MS, frames * 16);
    const started = performance.now();
    let raf = 0;
    const step = () => {
      const progress = Math.min(1, (performance.now() - started) / Math.max(total, 1));
      setShown(Math.ceil(progress * text.length));
      if (progress < 1) raf = requestAnimationFrame(step);
    };
    raf = requestAnimationFrame(step);
    return () => cancelAnimationFrame(raf);
  }, [animate, text]);
  return (
    <>
      <span aria-hidden={shown < text.length}>{text.slice(0, shown)}</span>
      {shown < text.length && <span className="sr-only">{text}</span>}
    </>
  );
}

/**
 * Terminal-style live log of what Sentinel's models actually reported for one
 * camera: detector output, tracker changes, rule decisions and alerts. Read-only.
 * Inside a live view it is linked with the AI Vision overlay: shared track
 * colors, hover highlighting in both directions and a "Now watching" strip.
 */
export default function InferenceTracePanel({ cameraId, className }: { cameraId: number; className?: string }) {
  const link = useLiveLink();
  const mode = link?.mode;
  const reducedMotion = link?.reducedMotion ?? false;
  const [lines, setLines] = useState<TraceEntry[]>([]);
  const [meta, setMeta] = useState<Pick<TraceResponse, 'inference' | 'models'> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [paused, setPaused] = useState(false);
  const [hidden, setHidden] = useState<Set<TraceStage>>(new Set());
  const [animated, setAnimated] = useState<Set<string>>(new Set());
  const cursorRef = useRef<string | null>(null);
  const loadedRef = useRef(false);
  const scrollRef = useRef<HTMLDivElement>(null);
  const stickRef = useRef(true);

  useEffect(() => {
    if (paused) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      try {
        const { data } = await inferenceTrace.get(cameraId, cursorRef.current, mode);
        if (!active) return;
        setError(null);
        setMeta({ inference: data.inference, models: data.models });
        if (data.entries.length > 0) {
          cursorRef.current = data.cursor;
          if (loadedRef.current && !reducedMotion) {
            const fresh = data.entries.filter((e) => !INSTANT_STAGES.has(e.stage)).map((e) => e.id);
            if (fresh.length) setAnimated((prev) => new Set([...prev, ...fresh].slice(-50)));
          }
          setLines((prev) => [...prev, ...data.entries].slice(-MAX_LINES));
        }
        loadedRef.current = true;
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
  }, [cameraId, paused, mode, reducedMotion]);

  useEffect(() => {
    const el = scrollRef.current;
    if (el && stickRef.current) el.scrollTop = el.scrollHeight;
  }, [lines]);

  const onScroll = () => {
    const el = scrollRef.current;
    if (!el) return;
    stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
  };

  const visible = useMemo(() => lines.filter((line) => !hidden.has(line.stage)), [lines, hidden]);
  const running = meta?.inference.state === 'running';
  const hovered = link?.hoveredTrack ?? null;

  const toggleStage = (stage: TraceStage) =>
    setHidden((prev) => {
      const next = new Set(prev);
      if (next.has(stage)) next.delete(stage);
      else next.add(stage);
      return next;
    });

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
            <span key={m.stage} className={m.available ? STAGE_STYLE[m.stage] : 'text-slate-400'}>
              {m.available ? '●' : '○'} {m.name}
              {!m.available && ' (not running)'}
            </span>
          ))}
        </div>
      )}

      {link && (
        <div className="border-b border-slate-800 px-3 py-1.5" aria-label={LIVE_COPY.nowWatching}>
          <p className="mb-1 text-[10px] uppercase tracking-wider text-slate-500">{LIVE_COPY.nowWatching}</p>
          {link.watching.length === 0 ? (
            <p className="text-slate-400">{LIVE_COPY.nothingTracked}</p>
          ) : (
            <ul className="flex gap-1.5 overflow-x-auto pb-1">
              {link.watching.map((track) => (
                <IdentityCard
                  key={track.id}
                  track={track}
                  highlighted={hovered === track.id}
                  showId={link.mode !== 'cinematic'}
                  onHover={link.setHoveredTrack}
                />
              ))}
            </ul>
          )}
        </div>
      )}

      <div className="flex flex-wrap gap-1 border-b border-slate-800 px-3 py-1.5" role="group" aria-label="Filter trace by stage">
        {FILTER_STAGES.map((stage) => (
          <button
            key={stage}
            type="button"
            aria-pressed={!hidden.has(stage)}
            onClick={() => toggleStage(stage)}
            className={cn(
              'rounded px-1.5 py-0.5 text-[10px]',
              hidden.has(stage) ? 'text-slate-400 line-through' : cn('bg-slate-800/80', STAGE_STYLE[stage]),
            )}
          >
            {STAGE_LABELS[stage]}
          </button>
        ))}
      </div>

      <div
        ref={scrollRef}
        onScroll={onScroll}
        role="log"
        aria-live="off"
        className="min-h-0 flex-1 overflow-y-auto px-3 py-2"
      >
        {visible.length === 0 && (
          <p className="text-slate-500">
            {error ?? (running ? 'Waiting for the models to report…' : 'Waiting for inference to start…')}
          </p>
        )}
        {visible.map((line) => {
          const track = trackOf(line);
          const highlighted = track !== null && hovered === track;
          return (
            <div
              key={line.id}
              className={cn('whitespace-pre-wrap break-words rounded-sm', highlighted && 'bg-white/10')}
              data-track={track ?? undefined}
              onMouseEnter={track !== null && link ? () => link.setHoveredTrack(track) : undefined}
              onMouseLeave={track !== null && link ? () => link.setHoveredTrack(null) : undefined}
            >
              <span className="text-slate-400">{timeOf(line.ts)} </span>
              {track !== null && (
                <span
                  className="mr-1 inline-block h-2 w-2 rounded-sm align-middle"
                  style={{ backgroundColor: trackColor(track) }}
                  aria-label={`track ${track}`}
                  role="img"
                />
              )}
              <span className="text-slate-500">[{line.stage.padEnd(7, ' ')}] </span>
              <span className={lineStageStyle(line)}>
                <TypedText text={line.message} animate={animated.has(line.id)} />
              </span>
            </div>
          );
        })}
        {error && visible.length > 0 && <p className="text-amber-400">{error}</p>}
        {!paused && <span className="inline-block h-3 w-1.5 animate-pulse bg-emerald-400/80 align-middle" />}
      </div>
    </section>
  );
}
