/** RiskMeasureTable: VaR and expected shortfall in dollars, of capital and of gross notional. */
import { EM_DASH, NOT_RECORDED } from '@/lib/evidence'
import { fmt, pct } from '@/lib/fmt'
import type { components } from '@/api/schema'

type RiskReport = components['schemas']['RiskReportResponse']

const HEADINGS = ['Measure', 'USD', '% of capital', '% of gross notional']

/** Reports from before the as-of date hold neither the shares of gross notional nor the test. */
function isOlderReport(risk: RiskReport): boolean {
  return risk.as_of_date == null && risk.var_backtest == null
}

export function RiskMeasureTable({ risk }: { risk: RiskReport }) {
  const missing = isOlderReport(risk) ? NOT_RECORDED : EM_DASH
  const usd = (value: number | null) => (value === null ? missing : fmt.compactUsd(value))
  const share = (value: number | null | undefined) => (value == null ? missing : pct(value, 2))

  const rows: [string, string, string, string][] = [
    [
      'VaR 95%',
      usd(risk.portfolio_var_95),
      share(risk.portfolio_var_95_pct),
      share(risk.portfolio_var_95_pct_gross),
    ],
    [
      'VaR 99%',
      usd(risk.portfolio_var_99),
      share(risk.portfolio_var_99_pct),
      share(risk.portfolio_var_99_pct_gross),
    ],
    [
      'ES 95%',
      usd(risk.portfolio_es_95),
      share(risk.portfolio_es_95_pct),
      share(risk.portfolio_es_95_pct_gross),
    ],
    [
      'ES 99%',
      usd(risk.portfolio_es_99),
      share(risk.portfolio_es_99_pct),
      share(risk.portfolio_es_99_pct_gross),
    ],
  ]

  return (
    <div className="flex flex-col gap-2">
      <p className="font-mono text-xs text-text-secondary">
        As of {risk.as_of_date ?? missing}, window {risk.lookback_days} days
        {risk.n_obs != null && ` (${risk.n_obs} used)`}
      </p>
      <div className="overflow-hidden rounded border border-border-default">
        <table aria-label="Risk measures" className="w-full border-collapse text-sm">
          <thead className="bg-bg-raised">
            <tr>
              {HEADINGS.map((heading) => (
                <th
                  key={heading}
                  scope="col"
                  className="px-3 py-2 text-left text-xs font-medium text-text-secondary"
                >
                  {heading}
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-border-default font-mono text-xs">
            {rows.map(([label, ...values]) => (
              <tr key={label}>
                <td className="px-3 py-2 text-text-secondary">{label}</td>
                {values.map((value, i) => (
                  <td key={HEADINGS[i + 1]} className="px-3 py-2 text-text-primary">
                    {value}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="font-mono text-xs text-text-secondary">
        Historical simulation on the realized P&amp;L of the strategy. A positive value is a loss.
        Gross notional is the average of the window.
      </p>
    </div>
  )
}
