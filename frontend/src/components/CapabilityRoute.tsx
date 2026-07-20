import { type ReactNode, useEffect, useState } from 'react';
import { AlertTriangle } from 'lucide-react';
import { systemApi, type ProductCapability } from '../lib/api';

interface CapabilityRouteProps {
  capability: string;
  children: ReactNode;
}

type CapabilityState =
  | { phase: 'loading' }
  | { phase: 'loaded'; capability: ProductCapability | null }
  | { phase: 'error' };

export default function CapabilityRoute({
  capability: key,
  children,
}: CapabilityRouteProps) {
  const [state, setState] = useState<CapabilityState>({ phase: 'loading' });

  useEffect(() => {
    let active = true;
    systemApi.capabilities()
      .then(({ data }) => {
        if (!active) return;
        setState({
          phase: 'loaded',
          capability:
            data.capabilities.find((item) => item.key === key) ?? null,
        });
      })
      .catch(() => {
        if (active) setState({ phase: 'error' });
      });
    return () => {
      active = false;
    };
  }, [key]);

  if (state.phase === 'loading') {
    return (
      <div className="flex items-center justify-center h-64 text-sm text-slate-500">
        Checking installed capabilities...
      </div>
    );
  }

  if (state.phase === 'error') {
    return (
      <CapabilityMessage
        title="Capability status unavailable"
        detail="Sentinel could not verify this feature with the appliance. Refresh after API connectivity is restored."
      />
    );
  }

  if (!state.capability?.available) {
    return (
      <CapabilityMessage
        title="Feature not installed"
        detail={
          state.capability?.reason ??
          'This route is not provided by the installed Sentinel runtime.'
        }
      />
    );
  }

  if (!state.capability.ready) {
    return (
      <CapabilityMessage
        title="Feature not ready"
        detail={
          state.capability.reason ??
          'Finish model and runtime provisioning before using this feature.'
        }
      />
    );
  }

  return children;
}

function CapabilityMessage({
  title,
  detail,
}: {
  title: string;
  detail: string;
}) {
  return (
    <div className="max-w-xl mx-auto mt-16 rounded-xl border border-amber-500/20 bg-amber-500/5 p-6">
      <div className="flex items-start gap-3">
        <AlertTriangle className="w-5 h-5 text-amber-400 flex-shrink-0 mt-0.5" />
        <div>
          <h1 className="text-lg font-semibold text-slate-100">{title}</h1>
          <p className="text-sm text-slate-400 mt-2">{detail}</p>
        </div>
      </div>
    </div>
  );
}
