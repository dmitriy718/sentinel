import { cn } from '@/lib/utils';

interface SkeletonProps {
  className?: string;
}

export function Skeleton({ className }: SkeletonProps) {
  return <div className={cn('skeleton-block', className)} />;
}

export function StatCardSkeleton() {
  return (
    <div className="glass-card p-5 space-y-3">
      <Skeleton className="h-3 w-20" />
      <Skeleton className="h-8 w-16" />
      <Skeleton className="h-2 w-24" />
    </div>
  );
}

export function CameraFeedSkeleton() {
  return (
    <div className="glass-card overflow-hidden">
      <Skeleton className="aspect-video" />
      <div className="px-4 py-3 flex justify-between items-center">
        <Skeleton className="h-4 w-28" />
        <Skeleton className="h-5 w-12 rounded-full" />
      </div>
    </div>
  );
}

export function AlertItemSkeleton() {
  return (
    <div className="glass-card p-4 space-y-2">
      <div className="flex items-center gap-3">
        <Skeleton className="h-5 w-16 rounded-full" />
        <Skeleton className="h-4 w-32" />
      </div>
      <Skeleton className="h-3 w-48" />
    </div>
  );
}
