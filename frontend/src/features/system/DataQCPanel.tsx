import { useDataQC } from '@/api/hooks'
import { DATA_HEALTH } from '@/lib/data-health'

interface DataQCPanelProps {
  asset: string | null
}

export function DataQCPanel({ asset }: DataQCPanelProps) {
  const { data: qc, isLoading, error } = useDataQC(asset)

  if (!asset) return null

  if (isLoading) {
    return <div className="h-24 animate-pulse rounded border border-border-default bg-bg-raised" />
  }

  if (error || !qc) {
    return (
      <div className="rounded border border-border-default bg-bg-panel px-4 py-3">
        <p className="text-xs text-text-secondary">QC report unavailable.</p>
      </div>
    )
  }

  const health = DATA_HEALTH[qc.data_health]
  const counts = [
    { label: 'DUPLICATE DATES', value: qc.duplicate_dates, flagged: true },
    { label: 'HIGH UNDER LOW', value: qc.ohlc_violations, flagged: true },
    { label: 'MOVES OVER 15% A DAY', value: qc.large_gap_flags, flagged: true },
    { label: 'CLOSE OUTSIDE RANGE', value: qc.close_outside_range, flagged: false },
    { label: 'ZERO VOLUME DAYS', value: qc.zero_volume_days, flagged: false },
  ]

  return (
    <div className="space-y-3">
      {/* Health badge row */}
      <div className="flex items-center gap-2">
        <span
          className="inline-block h-2 w-2 rounded-full"
          style={{ backgroundColor: health.color }}
        />
        <span className="text-xs font-medium text-text-primary">{health.label}</span>
        <span className="text-xs text-text-secondary">
          {`${qc.bar_count.toLocaleString('en-US')} bars \u00b7 ${qc.from_date || '\u2014'} \u2192 ${qc.to_date || '\u2014'}`}
        </span>
      </div>

      {/* Metrics grid */}
      <div className="grid grid-cols-5 gap-3">
        {counts.map(({ label, value, flagged }) => (
          <div key={label} className="rounded border border-border-default bg-bg-panel p-3">
            <p className="text-xs uppercase tracking-wider text-text-secondary">{label}</p>
            <p
              className={`mt-1 font-mono text-sm font-medium ${
                flagged && value > 0 ? 'text-warn' : 'text-text-primary'
              }`}
            >
              {value}
            </p>
          </div>
        ))}
      </div>

      {qc.anomalies.length > 0 && (
        <div className="border-warn/30 bg-warn/5 space-y-1 rounded border p-3">
          <p className="text-xs font-medium uppercase tracking-wider text-warn">Anomalies</p>
          {qc.anomalies.map((anomaly) => (
            <p key={anomaly} className="font-mono text-xs text-text-secondary">
              · {anomaly}
            </p>
          ))}
        </div>
      )}

      {qc.notes.length > 0 && (
        <div className="space-y-1 rounded border border-border-default p-3">
          <p className="text-xs font-medium uppercase tracking-wider text-text-secondary">Notes</p>
          {qc.notes.map((note) => (
            <p key={note} className="font-mono text-xs text-text-secondary">
              {`\u00b7 ${note}`}
            </p>
          ))}
        </div>
      )}

      {qc.close_outside_range > 0 && (
        <p className="text-xs leading-relaxed text-text-secondary">
          A settlement price is a volume-weighted average and can lie outside the traded high and
          low of its day (ADR-001 section 3.1.4). It does not lower the health of the data.
        </p>
      )}
    </div>
  )
}
