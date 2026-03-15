import { useState } from 'react';

export default function ROI() {
  const [guards, setGuards] = useState(1);
  const [guardCost, setGuardCost] = useState(3500);
  const [shrinkLoss, setShrinkLoss] = useState(2000);
  const [currentCamCost, setCurrentCamCost] = useState(200);
  const [employees, setEmployees] = useState(10);

  // Conservative estimates
  const sentinelMonthlyCost = 299; // Standard tier
  const guardReduction = 0.5; // Replace 50% of guard hours
  const shrinkReduction = 0.3; // Reduce theft/shrink by 30%
  const productivityGain = 0.05; // 5% employee productivity improvement

  const monthlySavingsGuard = guards * guardCost * guardReduction;
  const monthlySavingsShrink = shrinkLoss * shrinkReduction;
  const monthlySavingsProductivity = employees * 4000 * productivityGain; // avg salary $4k
  const monthlyCurrentCamSavings = currentCamCost; // replaces existing camera cost

  const totalMonthlySavings = monthlySavingsGuard + monthlySavingsShrink +
    monthlySavingsProductivity + monthlyCurrentCamSavings;
  const netMonthlySavings = totalMonthlySavings - sentinelMonthlyCost;
  const annualSavings = netMonthlySavings * 12;
  const threeYearSavings = annualSavings * 3;

  const setupCost = 2499; // one-time hardware + installation
  const paybackMonths = netMonthlySavings > 0
    ? Math.ceil(setupCost / netMonthlySavings)
    : 999;

  return (
    <div className="max-w-4xl mx-auto">
      <h1 className="text-2xl font-bold mb-2">ROI Calculator</h1>
      <p className="text-gray-400 mb-8">See how much Sentinel AI saves your business</p>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-8">
        <div className="space-y-6">
          <div className="bg-gray-900 rounded-xl border border-gray-800 p-6">
            <h2 className="text-lg font-semibold mb-4">Your Current Costs</h2>

            <div className="space-y-4">
              <div>
                <label className="block text-sm text-gray-400 mb-1">Security guards</label>
                <input type="number" value={guards} onChange={e => setGuards(Number(e.target.value))}
                  className="w-full bg-gray-800 border border-gray-700 rounded-lg px-3 py-2 text-white" />
              </div>
              <div>
                <label className="block text-sm text-gray-400 mb-1">Monthly cost per guard ($)</label>
                <input type="number" value={guardCost} onChange={e => setGuardCost(Number(e.target.value))}
                  className="w-full bg-gray-800 border border-gray-700 rounded-lg px-3 py-2 text-white" />
              </div>
              <div>
                <label className="block text-sm text-gray-400 mb-1">Monthly theft/shrink losses ($)</label>
                <input type="number" value={shrinkLoss} onChange={e => setShrinkLoss(Number(e.target.value))}
                  className="w-full bg-gray-800 border border-gray-700 rounded-lg px-3 py-2 text-white" />
              </div>
              <div>
                <label className="block text-sm text-gray-400 mb-1">Current camera system monthly cost ($)</label>
                <input type="number" value={currentCamCost} onChange={e => setCurrentCamCost(Number(e.target.value))}
                  className="w-full bg-gray-800 border border-gray-700 rounded-lg px-3 py-2 text-white" />
              </div>
              <div>
                <label className="block text-sm text-gray-400 mb-1">Number of employees</label>
                <input type="number" value={employees} onChange={e => setEmployees(Number(e.target.value))}
                  className="w-full bg-gray-800 border border-gray-700 rounded-lg px-3 py-2 text-white" />
              </div>
            </div>
          </div>
        </div>

        <div className="space-y-6">
          <div className="bg-gray-900 rounded-xl border border-gray-800 p-6">
            <h2 className="text-lg font-semibold mb-4">Savings Breakdown</h2>

            <div className="space-y-3 text-sm">
              <div className="flex justify-between">
                <span className="text-gray-400">Guard hours reduced (50%)</span>
                <span className="text-green-400 font-medium">${monthlySavingsGuard.toLocaleString()}/mo</span>
              </div>
              <div className="flex justify-between">
                <span className="text-gray-400">Theft/shrink reduced (30%)</span>
                <span className="text-green-400 font-medium">${monthlySavingsShrink.toLocaleString()}/mo</span>
              </div>
              <div className="flex justify-between">
                <span className="text-gray-400">Productivity improvement (5%)</span>
                <span className="text-green-400 font-medium">${monthlySavingsProductivity.toLocaleString()}/mo</span>
              </div>
              <div className="flex justify-between">
                <span className="text-gray-400">Replaces current camera system</span>
                <span className="text-green-400 font-medium">${monthlyCurrentCamSavings.toLocaleString()}/mo</span>
              </div>
              <div className="border-t border-gray-700 pt-2 flex justify-between font-medium">
                <span>Total monthly savings</span>
                <span className="text-green-400">${totalMonthlySavings.toLocaleString()}/mo</span>
              </div>
              <div className="flex justify-between text-gray-500">
                <span>Sentinel AI cost</span>
                <span className="text-red-400">-${sentinelMonthlyCost}/mo</span>
              </div>
              <div className="border-t border-gray-700 pt-2 flex justify-between font-bold text-lg">
                <span>Net monthly savings</span>
                <span className="text-green-400">${netMonthlySavings.toLocaleString()}/mo</span>
              </div>
            </div>
          </div>

          <div className="grid grid-cols-3 gap-4">
            <div className="bg-gray-900 rounded-xl border border-gray-800 p-4 text-center">
              <div className="text-2xl font-bold text-green-400">
                {paybackMonths < 999 ? `${paybackMonths}` : 'N/A'}
              </div>
              <div className="text-gray-500 text-xs mt-1">months payback</div>
            </div>
            <div className="bg-gray-900 rounded-xl border border-gray-800 p-4 text-center">
              <div className="text-2xl font-bold text-blue-400">
                ${(annualSavings / 1000).toFixed(0)}k
              </div>
              <div className="text-gray-500 text-xs mt-1">annual savings</div>
            </div>
            <div className="bg-gray-900 rounded-xl border border-gray-800 p-4 text-center">
              <div className="text-2xl font-bold text-purple-400">
                ${(threeYearSavings / 1000).toFixed(0)}k
              </div>
              <div className="text-gray-500 text-xs mt-1">3-year savings</div>
            </div>
          </div>

          <div className="bg-blue-900/20 border border-blue-800 rounded-xl p-4 text-sm text-blue-300">
            <p className="font-medium mb-1">Conservative estimates used:</p>
            <ul className="text-blue-400 space-y-0.5 text-xs">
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
