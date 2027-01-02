/**
 * RunValidationTab — launch a validation of the strategy of a run and show its report.
 *
 * Two questions: does choosing parameters on the past work on the bars after it (walk-forward
 * optimisation, the default), and are fixed parameters stable over time.
 *
 * Pre-launch: two columns. Post-launch: one full-width column for charts and tables.
 */
import { useState } from 'react'
import { useValidationLaunch } from '@/api/hooks/useValidationLaunch'
import { useValidationStatus } from '@/api/hooks/useValidationStatus'
import { useValidationReport } from '@/api/hooks/useValidationReport'
import { ValidationReportView } from '@/features/runs/ValidationReportView'
import {
  LAUNCH_LABEL,
  MODE_LABEL,
  MODE_TEXT,
  type ValidationMode,
} from '@/features/runs/validationWords'
import { cn } from '@/lib/cn'
import { RequestError } from '@/components/layout/RequestError'
import { Panel } from '@/ui/Panel'
import { Button } from '@/ui/button'
import { NumberInput } from '@/ui/NumberInput'

interface RunValidationTabProps {
  /** The run to validate. The server takes its sizing, costs, capital and period. */
  runId: string | null
  // Passed from RunDetail — avoids duplicate fetch of run metadata
  // run.asset, run.strategy (NOT run.strategy_name — F16 confirmed), run.params
  asset: string | null
  strategyName: string | null
  parameters: Record<string, unknown> | null
}

export function RunValidationTab({
  runId,
  asset,
  strategyName,
  parameters,
}: RunValidationTabProps) {
  const [validationId, setValidationId] = useState<string | null>(null)
  const [mode, setMode] = useState<ValidationMode>('optimise')
  const [nSplits, setNSplits] = useState(5)
  const [embargoBars, setEmbargoBars] = useState(10)

  const launch = useValidationLaunch()
  const { data: status } = useValidationStatus(validationId)
  const { data: report } = useValidationReport(status?.status === 'complete' ? validationId : null)

  const isPolling = status?.status === 'queued' || status?.status === 'running'
  const canLaunch =
    !!runId && !!asset && !!strategyName && !!parameters && !launch.isPending && !validationId

  function handleLaunch() {
    if (!runId || !asset || !strategyName || !parameters) return
    launch.mutate(
      {
        asset,
        strategy_name: strategyName,
        parameters,
        n_splits: nSplits,
        embargo_bars: embargoBars,
        mode,
        grid: null,
        run_id: runId,
      },
      {
        onSuccess: (data) => setValidationId(data.validation_run_id),
      }
    )
  }

  if (validationId === null) {
    return (
      <div className="grid min-h-0 flex-1 grid-cols-2 gap-6 overflow-hidden">
        {/* Left — config (FuturesCurve Configuration panel pattern) */}
        <div className="min-h-0 overflow-y-auto">
          <Panel title="Configuration">
            <div className="flex flex-col gap-4">
              <div className="gap-1.5 flex flex-col">
                <span className="text-xs font-medium uppercase tracking-wide text-text-secondary">
                  Asset
                </span>
                <p className="font-mono text-sm text-text-primary">{asset ?? '—'}</p>
              </div>
              <div className="gap-1.5 flex flex-col">
                <span className="text-xs font-medium uppercase tracking-wide text-text-secondary">
                  Strategy
                </span>
                <p className="font-mono text-sm text-text-primary">{strategyName ?? '—'}</p>
              </div>
              {parameters && (
                <div className="gap-1.5 flex flex-col">
                  <span className="text-xs font-medium uppercase tracking-wide text-text-secondary">
                    Parameters
                  </span>
                  <p className="font-mono text-xs text-text-secondary">
                    {Object.entries(parameters)
                      .map(([k, v]) => `${k}: ${String(v)}`)
                      .join(' · ')}
                  </p>
                </div>
              )}
              <div className="gap-1.5 flex flex-col">
                <span className="text-xs font-medium uppercase tracking-wide text-text-secondary">
                  Mode
                </span>
                <div className="flex w-full overflow-hidden rounded-sm border border-border-strong">
                  {(['optimise', 'fixed'] as const).map((option) => (
                    <button
                      key={option}
                      type="button"
                      aria-pressed={mode === option}
                      onClick={() => setMode(option)}
                      className={cn(
                        'flex-1 border-r border-border-strong px-2 py-1 font-mono text-xs last:border-r-0',
                        'transition-colors duration-fast',
                        mode === option
                          ? 'bg-accent font-medium text-bg-app'
                          : 'bg-bg-app text-text-secondary hover:bg-bg-hover hover:text-text-primary'
                      )}
                    >
                      {MODE_LABEL[option]}
                    </button>
                  ))}
                </div>
              </div>
              <div className="flex flex-col gap-1">
                <label className="text-sm text-text-secondary">Walk-forward splits</label>
                <NumberInput
                  value={nSplits}
                  onChange={(v) => setNSplits(Math.max(2, Math.min(20, v)))}
                  min={2}
                  max={20}
                  step={1}
                  aria-label="Walk-forward splits"
                />
              </div>
              <div className="flex flex-col gap-1">
                <label className="text-sm text-text-secondary">Embargo bars</label>
                <NumberInput
                  value={embargoBars}
                  onChange={(v) => setEmbargoBars(Math.max(0, Math.min(63, v)))}
                  min={0}
                  max={63}
                  step={1}
                  aria-label="Embargo bars"
                />
              </div>
            </div>
          </Panel>
        </div>

        {/* Right — launch (FuturesCurve View panel pattern) */}
        <div className="min-h-0">
          <Panel title="Validation">
            <div className="flex flex-col gap-4">
              <Button
                variant="primary"
                disabled={!canLaunch}
                onClick={handleLaunch}
                className="w-full"
                loading={launch.isPending}
              >
                {launch.isPending ? 'Launching…' : LAUNCH_LABEL[mode]}
              </Button>
              <RequestError error={launch.error} />
              <p className="text-xs text-text-secondary">{MODE_TEXT[mode]}</p>
              <p className="text-xs text-text-secondary">
                It trades as this run did: the same sizing, costs, capital and period. The report
                states them.
              </p>
            </div>
          </Panel>
        </div>
      </div>
    )
  }

  // Post-launch — full-width results
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto">
      <button
        type="button"
        onClick={() => setValidationId(null)}
        className="w-fit text-xs text-text-accent hover:underline"
      >
        Change settings
      </button>

      {isPolling && (
        <p className="text-sm text-text-secondary">
          Running validation ({nSplits} folds)…
          {status.total != null &&
            ` ${status.completed ?? 0} of ${status.total} training evaluations`}
        </p>
      )}

      {status?.status === 'failed' && (
        <p className="text-sm text-loss">
          Validation failed
          {status.error ? `: ${status.error}` : '. Check the API logs for details.'}
        </p>
      )}

      {report && <ValidationReportView report={report} />}
    </div>
  )
}
