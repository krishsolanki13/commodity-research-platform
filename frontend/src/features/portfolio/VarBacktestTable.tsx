/**
 * VarBacktestTable: does the value at risk of earlier days hold on the day after them.
 *
 * A test that is not rejected proves nothing, so the words stay with the test: rejected or not
 * rejected at 5%, or why there is no test.
 */
import { EM_DASH, NOT_RECORDED } from '@/lib/evidence'
import { dec, pValue } from '@/lib/fmt'
import type { components } from '@/api/schema'

type VarBacktest = components['schemas']['VarBacktestResponse']

const LEVELS = ['95', '99']
const HEADINGS = [
  'VaR level',
  'Days tested',
  'Exceptions',
  'Expected',
  'Kupiec p-value',
  'Independence p-value',
  'Conditional coverage p-value',
  'Traffic light',
]
const SIGNIFICANCE = 0.05

function PValue({ value }: { value: number }) {
  const rejected = value < SIGNIFICANCE
  return (
    <>
      {pValue(value)}{' '}
      <span className={rejected ? 'text-warn' : 'text-text-secondary'}>
        {rejected ? 'rejected at 5%' : 'not rejected at 5%'}
      </span>
    </>
  )
}

export function VarBacktestTable({ backtest }: { backtest: VarBacktest | null | undefined }) {
  if (!backtest) {
    return <p className="font-mono text-xs text-text-secondary">{NOT_RECORDED}</p>
  }
  if (backtest.status !== 'ok') {
    return (
      <p className="font-mono text-xs text-text-secondary">
        Not applicable: {backtest.reason ?? NOT_RECORDED}
      </p>
    )
  }
  return (
    <div className="flex flex-col gap-2">
      <div className="overflow-x-auto rounded border border-border-default">
        <table aria-label="VaR backtest" className="w-full border-collapse text-sm">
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
          <tbody className="divide-y divide-border-default font-mono text-xs text-text-primary">
            {LEVELS.map((level) => {
              const row = backtest.levels?.[level]
              if (!row) return null
              return (
                <tr key={level}>
                  <td className="px-3 py-2">{level}%</td>
                  <td className="px-3 py-2">{row.n}</td>
                  <td className="px-3 py-2">{row.exceptions}</td>
                  <td className="px-3 py-2">{dec(row.expected, 1)}</td>
                  <td className="px-3 py-2">
                    <PValue value={row.kupiec_p} />
                  </td>
                  <td className="px-3 py-2">
                    <PValue value={row.christoffersen_p} />
                  </td>
                  <td className="px-3 py-2">
                    <PValue value={row.cc_p} />
                  </td>
                  <td className="px-3 py-2">
                    {level !== '99'
                      ? EM_DASH
                      : row.traffic_light
                        ? `${row.traffic_light} (${row.traffic_light_exceptions} in 250 days)`
                        : 'needs 250 tested days'}
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      <p className="font-mono text-xs text-text-secondary">
        Each day is tested against the VaR of the {backtest.window} days before it.
      </p>
    </div>
  )
}
