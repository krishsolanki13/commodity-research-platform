import { EM_DASH } from '@/lib/evidence'
import { dec, MINUS, pValue } from '@/lib/fmt'
import type { components } from '@/api/schema'

type AdfRow = components['schemas']['AdfRow']

const HEADINGS = ['Period', 'From', 'To', 'Days', 'tau', 'p-value']

function signed(value: number | null): string {
  if (value === null) return EM_DASH
  return value < 0 ? `${MINUS}${dec(-value, 2)}` : dec(value, 2)
}

/** Unit-root test of the 1:1 spread, on the whole window and on parts of it. */
export function AdfTable({ rows }: { rows: AdfRow[] }) {
  return (
    <div className="flex flex-col gap-2">
      <p className="text-xs font-medium uppercase tracking-wide text-text-secondary">
        ADF test of the 1:1 spread by period
      </p>
      <div className="overflow-hidden rounded border border-border-default">
        <table aria-label="ADF test by period" className="w-full border-collapse text-sm">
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
            {rows.map((row) => (
              <tr key={row.label}>
                <td className="px-3 py-2 text-text-primary">{row.label}</td>
                <td className="px-3 py-2 text-text-secondary">{row.start}</td>
                <td className="px-3 py-2 text-text-secondary">{row.end}</td>
                <td className="px-3 py-2 text-text-secondary">{row.n_obs}</td>
                <td className="px-3 py-2 text-text-primary">{signed(row.tau)}</td>
                <td className="px-3 py-2 text-text-primary">
                  {row.p_value === null ? 'too few days' : pValue(row.p_value)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="text-xs text-text-secondary">
        The hedge ratio of 1 is given, not estimated. A p-value under 0.05 speaks against a unit
        root in that period only.
      </p>
    </div>
  )
}
