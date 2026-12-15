import { useId, useState } from 'react';
import { DollarSign, TrendingUp, Calculator, Clock, Info } from 'lucide-react';
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/Card';
import { StatCard } from '@/components/ui/StatCard';

export default function ROI() {
  const [guards, setGuards] = useState(1);
  const [guardCost, setGuardCost] = useState(3500);
  const [guardReductionPct, setGuardReductionPct] = useState(25);
  const [shrinkLoss, setShrinkLoss] = useState(2000);
  const [shrinkReductionPct, setShrinkReductionPct] = useState(20);
  const [currentCamCost, setCurrentCamCost] = useState(200);

  const sentinelMonthlyCost = 299;
  const setupCost = 1499;

  const monthlySavingsGuard = Math.round(guards * guardCost * (Math.max(0, Math.min(100, guardReductionPct)) / 100));
  const monthlySavingsShrink = Math.round(shrinkLoss * (Math.max(0, Math.min(100, shrinkReductionPct)) / 100));
  const monthlyCurrentCamSavings = Math.max(0, currentCamCost);

  const totalMonthlySavings = monthlySavingsGuard + monthlySavingsShrink + monthlyCurrentCamSavings;
  const netMonthlySavings = totalMonthlySavings - sentinelMonthlyCost;
  const annualSavings = netMonthlySavings * 12;
  const threeYearSavings = annualSavings * 3;

  const paybackMonths = netMonthlySavings > 0
    ? Math.ceil(setupCost / netMonthlySavings)
    : 999;

  return (
    <div className="max-w-5xl mx-auto space-y-6 animate-fade-in">
      <div>
        <h1 className="text-2xl font-bold text-white">ROI Calculator</h1>
        <p className="text-sm text-slate-400 mt-1">
          Model potential cost differences for your site using your own numbers
        </p>
      </div>

      <div
        role="note"
        className="flex items-start gap-3 rounded-xl border border-amber-500/20 bg-amber-500/[0.06] p-4 text-sm text-slate-200"
      >
        <Info className="w-5 h-5 text-amber-300 flex-shrink-0 mt-0.5" aria-hidden="true" />
        <p>
          <strong>What-if scenario assumptions (not guaranteed outcomes):</strong> every figure below is an
          illustrative, user-editable planning input. Actual results depend on your site layout, staffing, and
          incident response procedures. Sentinel never tracks or scores employee work output.
        </p>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* Input Section */}
        <Card variant="glass">
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <Calculator className="w-4 h-4" aria-hidden="true" /> What-if scenario assumptions (not guaranteed outcomes)
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            <InputField label="Contracted security guards" value={guards} min={0} onChange={setGuards} />
            <InputField label="Monthly cost per guard ($)" value={guardCost} min={0} onChange={setGuardCost} />
            <InputField label="Assumed guard-hour reduction (%)" value={guardReductionPct} min={0} max={100} onChange={setGuardReductionPct} />
            <InputField label="Monthly shrink / loss estimate ($)" value={shrinkLoss} min={0} onChange={setShrinkLoss} />
            <InputField label="Assumed shrink reduction (%)" value={shrinkReductionPct} min={0} max={100} onChange={setShrinkReductionPct} />
            <InputField label="Replaced legacy VMS / cloud subscription ($/mo)" value={currentCamCost} min={0} onChange={setCurrentCamCost} />
          </CardContent>
        </Card>

        {/* Results Section */}
        <div className="space-y-6">
          <Card variant="glass">
            <CardHeader>
              <CardTitle className="flex items-center gap-2">
                <TrendingUp className="w-4 h-4" aria-hidden="true" /> Scenario Breakdown (Standard Tier)
              </CardTitle>
            </CardHeader>
            <CardContent className="space-y-3 text-sm">
              <SavingsRow label={`Estimated guard-hour offset (${guardReductionPct}% assumed)`} value={monthlySavingsGuard} />
              <SavingsRow label={`Estimated shrink offset (${shrinkReductionPct}% assumed)`} value={monthlySavingsShrink} />
              <SavingsRow label="Replaced camera / cloud subscription" value={monthlyCurrentCamSavings} />
              <div className="border-t border-slate-700/50 pt-2 flex justify-between font-medium">
                <span className="text-slate-200">Scenario gross monthly offset</span>
                <span className="text-emerald-400">${totalMonthlySavings.toLocaleString()}/mo</span>
              </div>
              <div className="flex justify-between text-slate-400">
                <span>Sentinel Standard subscription</span>
                <span className="text-red-400">-${sentinelMonthlyCost}/mo</span>
              </div>
              <div className="flex justify-between text-slate-400">
                <span>One-time Standard hardware &amp; setup</span>
                <span className="text-slate-300">${setupCost.toLocaleString()}</span>
              </div>
              <div className="border-t border-slate-700/50 pt-3 flex justify-between font-bold text-lg">
                <span className="text-white">Scenario net monthly difference</span>
                <span className={netMonthlySavings >= 0 ? 'text-emerald-400' : 'text-red-400'}>
                  {netMonthlySavings < 0 ? '-' : ''}${Math.abs(netMonthlySavings).toLocaleString()}/mo
                </span>
              </div>
            </CardContent>
          </Card>

          <div className="grid grid-cols-3 gap-3">
            <StatCard title="Payback" value={paybackMonths < 999 ? paybackMonths : 0} icon={Clock} color="emerald" subtitle={paybackMonths < 999 ? 'months (est.)' : 'not reached'} />
            <StatCard title="Annual" value={Math.round(annualSavings / 1000)} icon={DollarSign} color="blue" subtitle="thousand $ (est.)" />
            <StatCard title="3-Year" value={Math.round(threeYearSavings / 1000)} icon={TrendingUp} color="violet" subtitle="thousand $ (est.)" />
          </div>
        </div>
      </div>
    </div>
  );
}

function InputField({
  label,
  value,
  min,
  max,
  onChange,
}: {
  label: string;
  value: number;
  min?: number;
  max?: number;
  onChange: (v: number) => void;
}) {
  const id = useId();
  return (
    <div>
      <label htmlFor={id} className="block text-xs text-slate-400 mb-1.5 font-medium">
        {label}
      </label>
      <input
        id={id}
        type="number"
        min={min}
        max={max}
        value={value}
        onChange={(e) => onChange(Number(e.target.value))}
        className="input-field"
      />
    </div>
  );
}

function SavingsRow({ label, value }: { label: string; value: number }) {
  return (
    <div className="flex justify-between">
      <span className="text-slate-400">{label}</span>
      <span className="text-emerald-400 font-medium">${value.toLocaleString()}/mo</span>
    </div>
  );
}
