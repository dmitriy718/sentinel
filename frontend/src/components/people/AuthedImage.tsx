import { useEffect, useState } from 'react';
import { UserRound } from 'lucide-react';
import { faces } from '@/lib/api';
import { cn } from '@/lib/utils';

interface AuthedImageProps {
  path: string | null;
  alt: string;
  className?: string;
}

/**
 * Face images require the session credentials and must not be cached, so
 * they are fetched through the API client and shown from an object URL that
 * is revoked when the component unmounts or the path changes.
 */
export function AuthedImage({ path, alt, className }: AuthedImageProps) {
  const [loaded, setLoaded] = useState<{ path: string; url: string | null } | null>(null);

  useEffect(() => {
    if (!path || typeof URL.createObjectURL !== 'function') return;
    let active = true;
    let objectUrl: string | null = null;
    faces.fetchImage(path)
      .then(({ data }) => {
        if (!active) return;
        objectUrl = URL.createObjectURL(data);
        setLoaded({ path, url: objectUrl });
      })
      .catch(() => {
        if (active) setLoaded({ path, url: null });
      });
    return () => {
      active = false;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [path]);

  const url = loaded && loaded.path === path ? loaded.url : null;
  if (!url) {
    return (
      <div
        role="img"
        aria-label={path ? alt : `${alt} (no image)`}
        className={cn('flex items-center justify-center bg-slate-800/60 text-slate-500', className)}
      >
        <UserRound className="w-8 h-8" aria-hidden="true" />
      </div>
    );
  }
  return <img src={url} alt={alt} className={cn('object-cover', className)} />;
}
