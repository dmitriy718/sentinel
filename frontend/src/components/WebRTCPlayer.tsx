import { useEffect, useRef, useState } from 'react';
import { Radio, Zap } from 'lucide-react';

interface WebRTCPlayerProps {
  cameraId: number;
  ticket: string | null;
  fallbackUrl: string;
  className?: string;
  alt?: string;
  onError?: () => void;
  onLoaded?: () => void;
  preferWebRTC?: boolean;
}

export default function WebRTCPlayer({
  cameraId,
  ticket,
  fallbackUrl,
  className = '',
  alt = 'Live video feed',
  onError,
  onLoaded,
  preferWebRTC = true,
}: WebRTCPlayerProps) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const pcRef = useRef<RTCPeerConnection | null>(null);
  const [useFallback, setUseFallback] = useState(!preferWebRTC);

  useEffect(() => {
    if (!preferWebRTC || !ticket || typeof RTCPeerConnection === 'undefined') {
      return;
    }

    let active = true;
    const pc = new RTCPeerConnection({
      iceServers: [{ urls: 'stun:stun.l.google.com:19302' }],
    });
    pcRef.current = pc;

    pc.addTransceiver('video', { direction: 'recvonly' });

    pc.ontrack = (event) => {
      if (active && videoRef.current && event.streams[0]) {
        videoRef.current.srcObject = event.streams[0];
        setUseFallback(false);
        onLoaded?.();
      }
    };

    pc.oniceconnectionstatechange = () => {
      if (active && (pc.iceConnectionState === 'failed' || pc.iceConnectionState === 'disconnected')) {
        setUseFallback(true);
      }
    };

    const runNegotiation = async () => {
      try {
        const offer = await pc.createOffer();
        if (!active) return;
        await pc.setLocalDescription(offer);

        const response = await fetch(`/api/stream/${cameraId}/whep?ticket=${encodeURIComponent(ticket)}`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/sdp' },
          body: offer.sdp,
        });

        if (!response.ok) {
          throw new Error(`WHEP negotiation returned ${response.status}`);
        }

        const answerSdp = await response.text();
        if (!active) return;
        await pc.setRemoteDescription({
          type: 'answer',
          sdp: answerSdp,
        });
      } catch (err) {
        if (active) {
          console.warn('WebRTC WHEP failed; falling back to MJPEG stream:', err);
          setUseFallback(true);
        }
      }
    };

    runNegotiation();

    const fallbackTimer = setTimeout(() => {
      if (active && (!videoRef.current || !videoRef.current.srcObject)) {
        setUseFallback(true);
      }
    }, 1500);

    return () => {
      active = false;
      clearTimeout(fallbackTimer);
      pc.close();
      pcRef.current = null;
    };
  }, [cameraId, ticket, preferWebRTC, onLoaded]);

  if (useFallback) {
    return (
      <div className="relative w-full h-full">
        <img
          src={fallbackUrl}
          alt={alt}
          className={className}
          onError={onError}
          onLoad={onLoaded}
        />
        <div className="absolute bottom-2 right-2 flex items-center gap-1 bg-black/60 backdrop-blur-sm text-slate-300 text-[10px] px-1.5 py-0.5 rounded border border-slate-700">
          <Radio className="w-3 h-3 text-amber-400 animate-pulse" />
          <span>MJPEG</span>
        </div>
      </div>
    );
  }

  return (
    <div className="relative w-full h-full">
      <video
        ref={videoRef}
        autoPlay
        playsInline
        muted
        className={className}
        onLoadedData={onLoaded}
        onError={() => {
          setUseFallback(true);
          onError?.();
        }}
      />
      <div className="absolute bottom-2 right-2 flex items-center gap-1 bg-black/60 backdrop-blur-sm text-emerald-300 text-[10px] px-1.5 py-0.5 rounded border border-emerald-900/50">
        <Zap className="w-3 h-3 text-emerald-400" />
        <span>WebRTC &lt;200ms</span>
      </div>
    </div>
  );
}
