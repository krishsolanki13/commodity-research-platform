/** AltDataCoverageTable: what the stored reports of one source cover, one row per asset. */
import { useAltDataCoverage } from '@/api/hooks'
import { displayName } from '@/lib/commodity'
import { EM_DASH } from '@/lib/evidence'
import type { components } from '@/api/schema'

type AltDataCoverage = components['schemas']['AltDataCoverage']

export const PROXY_TEXT = 'proxy: US commercial crude stocks, same series as WTI'

const SERIES_HEADING = { cot: 'Contract code', eia: 'Series' }

function cells(row: AltDataCoverage): (string | number)[] {
  if (!row.available) return ['no data', EM_DASH, EM_DASH, EM_DASH, EM_DASH]
  return [
    row.series_id ?? EM_DASH,
    row.rows,
    row.first_report_date ?? EM_DASH,
    row.last_report_date ?? EM_DASH,
    row.last_effective_date ?? EM_DASH,
  ]
}

export function AltDataCoverageTable({ source }: { source: 'cot' | 'eia' }) {
  const { data } = useAltDataCoverage(source)
  if (!data) return null

  const headings = [
    'Asset',
    SERIES_HEADING[source],
    'Rows',
    'First report',
    'Last report',
    'Last effective date',
  ]

  return (
    <div className="mt-3 flex flex-col gap-2">
      <div className="overflow-hidden rounded border border-border-default">
        <table
          aria-label={`${source.toUpperCase()} coverage`}
          className="w-full border-collapse text-sm"
        >
          <thead className="bg-bg-raised">
            <tr>
              {headings.map((heading) => (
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
            {data.assets.map((row) => (
              <tr key={row.asset}>
                <td className="px-3 py-2 text-text-primary">
                  {displayName(row.asset)}
                  {row.proxy && <span className="block text-warn">{PROXY_TEXT}</span>}
                </td>
                {cells(row).map((cell, i) => (
                  <td key={headings[i + 1]} className="px-3 py-2 text-text-secondary">
                    {cell}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="text-xs text-text-secondary">Release dates follow a rule-based calendar.</p>
    </div>
  )
}
