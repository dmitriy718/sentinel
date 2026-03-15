import { useState } from 'react';
import { DollarSign, TrendingUp, Calculator, Clock } from 'lucide-react';
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/Card';
import { StatCard } from '@/components/ui/StatCard';

export default function ROI() {
  const [guards, setGuards] = useState(1);
  const [guardCost, setGuardCost] = useState(3500);
  const [shrinkLoss, setShrinkLoss] = useState(2000);
  const [currentCamCost, setCurrentCamCost] = useState(200);
  const [employees, setEmployees] = useState(10);

  const sentinelMonthlyCost = 299;
  const guardReduction = 0.5;
  const shrinkReduction = 0.3;
  const productivityGain = 0.05;

  const monthlySavingsGuard = guards * guardCost * guardReduction;
  const monthlySavingsShrink = shrinkLoss * shrinkReduction;
  const monthlySavingsProductivity = employees * 4000 * productivityGain;
  const monthlyCurrentCamSavings = currentCamCost;

  const totalMonthlySavings = monthlySavingsGuard + monthlySavingsShrink +
    monthlySavingsProductivity + monthlyCurrentCamSavings;
  const netMonthlySavings = totalMonthlySavings - sentinelMonthlyCost;
  const annualSavings = netMonthlySavings * 12;
  const threeYearSavings = annualSavings * 3;

  const setupCost = 2499;
  const paybackMonths = netMonthlySavings > 0
    ? Math.ceil(setupCost / netMonthlySavings)
    : 999;

  return (
    <div className="max-w-5xl mx-auto space-y-6 animate-fade-in">
      <div>
        <h1 className="text-2xl font-bold text-white">ROI Calculator</h1>
        <p className="text-sm text-slate-400 mt-1">See how much Sentinel AI saves your business</p>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* Input Section */}
        <Card variant="glass">
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <Calculator className="w-4 h-4" /> Your Current Costs
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            <InputField label="Security guards" value={guards} onChange={setGuards} />
            <InputField label="Monthly cost per guard ($)" value={guardCost} onChange={setGuardCost} />
            <InputField label="Monthly theft/shrink losses ($)" value={shrinkLoss} onChange={setShrinkLoss} />
            <InputField label="Current camera system monthly cost ($)" value={currentCamCost} onChange={setCurrentCamCost} />
            <InputField label="Number of employees" value={employees} onChange={setEmployees} />
          </CardContent>
        </Card>

        {/* Results Section */}
        <div className="space-y-6">
          <Card variant="glass">
            <CardHeader>
              <CardTitle className="flex items-center gap-2">
                <TrendingUp className="w-4 h-4" /> Savings Breakdown
              </CardTitle>
            </CardHeader>
            <CardContent className="space-y-3 text-sm">
              <SavingsRow label="Guard hours reduced (50%)" value={monthlySavingsGuard} />
              <SavingsRow label="Theft/shrink reduced (30%)" value={monthlySavingsShrink} />
              <SavingsRow label="Productivity improvement (5%)" value={monthlySavingsProductivity} />
              <SavingsRow label="Replaces current cameras" value={monthlyCurrentCamSavings} />
              <div className="border-t border-slate-700/50 pt-2 flex justify-between font-medium">
                <span className="text-slate-200">Total monthly savings</span>
                <span className="text-emerald-400">${totalMonthlySavings.toLocaleString()}/mo</span>
              </div>
              <div className="flex justify-between text-slate-500">
                <span>Sentinel AI cost</span>
                <span className="text-red-400">-${sentinelMonthlyCost}/mo</span>
              </div>
              <div className="border-t border-slate-700/50 pt-3 flex justify-between font-bold text-lg">
                <span className="text-white">Net monthly savings</span>
                <span className="text-emerald-400">${netMonthlySavings.toLocaleString()}/mo</span>
              </div>
            </CardContent>
          </Card>

          <div className="grid grid-cols-3 gap-3">
            <StatCard title="Payback" value={paybackMonths < 999 ? paybackMonths : 0} icon={Clock} color="emerald" subtitle="months" />
            <StatCard title="Annual" value={Math.round(annualSavings / 1000)} icon={DollarSign} color="blue" subtitle="thousand $" />
            <StatCard title="3-Year" value={Math.round(threeYearSavings / 1000)} icon={TrendingUp} color="violet" subtitle="thousand $" />
          </div>

          <div className="bg-horizon-500/5 border border-horizon-500/20 rounded-xl p-4 text-sm">
            <p className="font-medium text-horizon-300 mb-2">Conservative estimates used:</p>
            <ul className="text-horizon-400/80 space-y-1 text-xs">
              <li>50% reduction in security guard hours (not elimination)</li>
              <li>30% reduction in theft/shrink losses</li>
              <li>5% employee productivity gain from analytics insights</li>
            </ul>
          </div>
        </div>
      </div>
    </div>
  );
}

function InputField({ label, value, onChange }: { label: string; value: number; onChange: (v: number) => void }) {
  return (
    <div>
      <label className="block text-xs text-slate-400 mb-1.5 font-medium">{label}</label>
      <input
        type="number"
        value={value}
        onChange={e => onChange(Number(e.target.value))}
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
