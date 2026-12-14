import { CheckCircle2, CircleAlert } from 'lucide-react';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/Card';
import type { FaceStatus } from '@/lib/api';
import { cn } from '@/lib/utils';

interface Step {
  key: string;
  label: string;
  ok: boolean;
  next: string;
}

function steps(status: FaceStatus): Step[] {
  return [
    {
      key: 'enabled',
      label: 'Face recognition switched on for this appliance',
      ok: status.enabled,
      next: 'Ask your installer to enable face recognition in the Sentinel configuration (faces.enabled).',
    },
    {
      key: 'models',
      label: 'Face models installed',
      ok: status.models_ready,
      next: 'Install the face models on the appliance: run scripts/download_models.py --face.',
    },
    {
      key: 'service',
      label: 'Faces service running',
      ok: status.service === 'ready',
      next:
        status.service === 'not_reporting'
          ? 'The faces service is not reporting. Start the sentinel-faces service and check its logs.'
          : `The faces service reports "${status.service}". It will become ready on its own; check its logs if it stays this way.`,
    },
    {
      key: 'onboarding',
      label: 'Site onboarding finished',
      ok: status.onboarding_state === 'active',
      next: 'An owner sets the site location and acknowledges the biometric policy in Onboarding below.',
    },
  ];
}

export function StatusBanner({ status }: { status: FaceStatus }) {
  const items = steps(status);
  return (
    <Card variant="glass">
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          {status.ready ? (
            <CheckCircle2 className="w-4 h-4 text-emerald-400" aria-hidden="true" />
          ) : (
            <CircleAlert className="w-4 h-4 text-amber-400" aria-hidden="true" />
          )}
          {status.ready ? 'Face recognition is ready' : 'Face recognition is not ready yet'}
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        <ul className="space-y-2" aria-label="Readiness checklist">
          {items.map((item) => (
            <li key={item.key} className="flex items-start gap-2 text-sm" data-testid={`readiness-${item.key}`}>
              {item.ok ? (
                <CheckCircle2 className="w-4 h-4 mt-0.5 text-emerald-400 flex-shrink-0" aria-hidden="true" />
              ) : (
                <CircleAlert className="w-4 h-4 mt-0.5 text-amber-400 flex-shrink-0" aria-hidden="true" />
              )}
              <div>
                <p className="text-slate-200">
                  {item.label}
                  <span className={cn('ml-2 text-xs font-medium', item.ok ? 'text-emerald-400' : 'text-amber-400')}>
                    {item.ok ? 'Done' : 'Needs attention'}
                  </span>
                </p>
                {!item.ok && <p className="text-xs text-slate-400 mt-0.5">Next step: {item.next}</p>}
              </div>
            </li>
          ))}
        </ul>
        <p className="text-xs text-slate-500">
          Model {status.embedding_model}. Match bands come from similarity, which is not a probability; thresholds have
          not been measured at your site.
          {status.auto_enroll ? ' Automatic enrollment is on.' : ' Automatic enrollment is off.'}
        </p>
      </CardContent>
    </Card>
  );
}
