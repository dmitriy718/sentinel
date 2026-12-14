import { useEffect, useRef, useState } from 'react';
import { Play, Camera } from 'lucide-react';
import { cn } from '@/lib/utils';
import type { Alert } from '@/lib/api';

interface AlertThumbnailPreviewProps {
  alert: Alert;
  className?: string;
  isParentHovered?: boolean;
}

export function AlertThumbnailPreview({
  alert,
  className,
  isParentHovered = false,
}: AlertThumbnailPreviewProps) {
  const [isSelfHovered, setIsSelfHovered] = useState(false);
  const [playbackStarted, setIsPlaying] = useState(false);
  const [imgError, setImgError] = useState(false);
  const [videoError, setVideoError] = useState(false);
  const videoRef = useRef<HTMLVideoElement>(null);

  const isHovered = isSelfHovered || isParentHovered;
  const shouldPlay = isHovered && Boolean(alert.clip_path) && !videoError;

  // Append token to media URLs if available for auth resilience
  const token = typeof window !== 'undefined' ? localStorage.getItem('token') : null;
  const clipUrl = alert.clip_path
    ? (token && !alert.clip_path.includes('token=') ? `${alert.clip_path}?token=${encodeURIComponent(token)}` : alert.clip_path)
    : null;
  const thumbnailUrl = alert.thumbnail_path
    ? (token && !alert.thumbnail_path.includes('token=') ? `${alert.thumbnail_path}?token=${encodeURIComponent(token)}` : alert.thumbnail_path)
    : null;

  useEffect(() => {
    const video = videoRef.current;
    if (!video || !clipUrl || videoError) return;

    let active = true;
    if (shouldPlay) {
      video.muted = true;
      video.defaultMuted = true;
      video.currentTime = 0;
      video.playbackRate = 1.0;
      const playPromise = video.play();
      if (playPromise !== undefined) {
        playPromise
          .then(() => {
            if (active) setIsPlaying(true);
          })
          .catch(() => {
            if (active) setIsPlaying(false);
          });
      }
    } else {
      video.pause();
      video.currentTime = 0;
    }

    return () => {
      active = false;
    };
  }, [shouldPlay, clipUrl, videoError]);

  // Derived instead of reset in the effect: stopping hover hides the clip at once.
  const isPlaying = shouldPlay && playbackStarted;

  return (
    <div
      onMouseEnter={() => setIsSelfHovered(true)}
      onMouseLeave={() => setIsSelfHovered(false)}
      className={cn(
        'relative overflow-hidden rounded-lg bg-slate-900 border border-slate-700/60 flex-shrink-0 group/preview transition-all duration-200 select-none shadow-xs',
        isHovered && 'border-horizon-500/80 shadow-md shadow-horizon-500/10 ring-1 ring-horizon-500/40',
        className
      )}
    >
      {/* 1. Static Snapshot Image */}
      {thumbnailUrl && !imgError ? (
        <img
          src={thumbnailUrl}
          alt={alert.alert_type}
          onError={() => setImgError(true)}
          className={cn(
            'w-full h-full object-cover transition-all duration-300',
            isPlaying ? 'opacity-0' : 'opacity-100',
            isHovered && !isPlaying && 'scale-105 filter brightness-105'
          )}
        />
      ) : null}

      {/* 2. Mini Video Clip (Plays on Hover) */}
      {clipUrl && !videoError ? (
        <video
          ref={videoRef}
          src={clipUrl}
          muted
          autoPlay={false}
          loop
          playsInline
          preload="auto"
          onError={() => setVideoError(true)}
          className={cn(
            'absolute inset-0 w-full h-full object-cover transition-opacity duration-200',
            isPlaying ? 'opacity-100' : 'opacity-0 pointer-events-none'
          )}
        />
      ) : null}

      {/* 3. Fallback Placeholder if no media or on error */}
      {(!thumbnailUrl || imgError) && (!clipUrl || videoError || !isPlaying) && (
        <div className="absolute inset-0 flex flex-col items-center justify-center bg-slate-800/90 text-slate-400 p-1">
          <Camera className="w-5 h-5 text-slate-500 mb-0.5" />
          <span className="text-[10px] font-medium text-slate-500 uppercase tracking-wider">
            Snapshot
          </span>
        </div>
      )}

      {/* 4. Badges & Overlays */}
      {/* Duration / Snapshot Badge */}
      <div className="absolute bottom-1 right-1 flex items-center gap-1 bg-black/75 backdrop-blur-xs text-[10px] font-mono px-1.5 py-0.5 rounded text-slate-200 border border-white/10 pointer-events-none transition-all">
        {isPlaying ? (
          <>
            <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-ping mr-0.5" />
            <span className="text-emerald-300 font-semibold uppercase text-[9px] tracking-wider">Preview</span>
          </>
        ) : isHovered ? (
          <>
            <Play className="w-2.5 h-2.5 fill-current text-horizon-400" />
            <span className="text-horizon-300 font-medium">{alert.clip_duration ? `${Math.round(alert.clip_duration)}s` : '5s'}</span>
          </>
        ) : (
          <>
            {alert.clip_path && !videoError ? (
              <Play className="w-2.5 h-2.5 fill-current text-slate-300" />
            ) : (
              <Camera className="w-2.5 h-2.5 text-slate-300" />
            )}
            <span>{alert.clip_duration ? `${Math.round(alert.clip_duration)}s` : '5s'}</span>
          </>
        )}
      </div>

      {/* Top Animated Accent Bar on Hover */}
      {isHovered && (
        <div className="absolute top-0 left-0 right-0 h-0.5 bg-gradient-to-r from-horizon-400 to-emerald-400 animate-pulse" />
      )}
    </div>
  );
}
