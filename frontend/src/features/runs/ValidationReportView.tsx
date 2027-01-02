/**
 * ValidationReportView: a finished validation report.
 *
 * The words "out-of-sample" appear only when the report says its returns are. A fixed-parameter
 * report shows the same strategy on earlier and later windows and claims nothing beyond that.
 */
import { EquityCurveChart } from '@/components/charts/EquityCurveChart'
import { WalkForwardChart } from '@/components/charts/WalkForwardChart'
import { MetricGrid } from '@/components/data/MetricGrid'
import type { MetricStatProps } from '@/components/data/MetricStat'
import {
  dsrMethodText,
  executionLines,
  MODE_LABEL,
  OUT_OF_SAMPLE_SCOPE,
  parameterText,
  standardErrorText,
  windowNames,
  type ValidationReport,
} from '@/features/runs/validationWords'
import { ValidationFoldTable } from '@/features/runs/ValidationFoldTable'
import { NOT_RECORDED } from '@/lib/evidence'
import { dec, MINUS } from '@/lib/fmt'

const HEADING = 'text-xs font-medium uppercase tracking-wide text-text-secondary'
const LINE = 'font-mono text-xs text-text-secondary'
const LATER_WINDOW_MEAN = 'Mean over all folds with a Sharpe, valid or not'

function probability(value: number | null): string | null {
  return value === null ? null : dec(value, 3)
}

function sharpe(value: number | null | undefined): string | null {
  if (value == null) return null
  return value < 0 ? `${MINUS}${dec(-value, 2)}` : dec(value, 2)
}

/** The stitched test track of an optimisation. */
function TrackResult({ report }: { report: ValidationReport }) {
  const unseen = report.returns_basis === 'out_of_sample'
  const series = report.oos_series
  const metrics: MetricStatProps[] = [
    {
      label: 'SHARPE',
      value: sharpe(report.outsample_sharpe),
      format: 'raw',
      tone: 'neutral',
    },
    {
      label: 'SORTINO',
      value: sharpe(report.outsample_sortino),
      format: 'raw',
      tone: 'neutral',
    },
    { label: 'TOTAL RETURN', value: report.outsample_return, format: 'percent' },
    { label: 'MAX DRAWDOWN', value: report.outsample_max_drawdown, format: 'drawdown' },
  ]
  return (
    <section className="flex flex-col gap-3">
      <p className={HEADING}>{unseen ? 'Out-of-sample track' : 'Test track'}</p>
      <MetricGrid columns={4} metrics={metrics} />
      {series && (
        <EquityCurveChart
          equity={{ index: series.index, columns: { value: series.columns.equity ?? [] } }}
          title={unseen ? 'Out-of-sample equity' : 'Test equity'}
          height={260}
        />
      )}
      {unseen && <p className="text-xs text-text-secondary">{OUT_OF_SAMPLE_SCOPE}</p>}
    </section>
  )
}

/** The unchanged parameters over the full period and over the later windows. */
function StabilityResult({ report }: { report: ValidationReport }) {
  const metrics: MetricStatProps[] = [
    {
      label: 'SHARPE, FULL PERIOD',
      value: sharpe(report.insample_sharpe),
      format: 'raw',
      tone: 'neutral',
    },
    { label: 'RETURN, FULL PERIOD', value: report.insample_return, format: 'percent' },
    {
      label: 'MEAN LATER-WINDOW SHARPE',
      value: sharpe(report.outsample_sharpe),
      format: 'raw',
      tone: 'neutral',
      hint: LATER_WINDOW_MEAN,
    },
    {
      label: 'MEAN LATER-WINDOW RETURN',
      value: report.outsample_return,
      format: 'percent',
      hint: LATER_WINDOW_MEAN,
    },
  ]
  return (
    <section className="flex flex-col gap-3">
      <p className={HEADING}>Unchanged parameters over time</p>
      <MetricGrid columns={4} metrics={metrics} />
    </section>
  )
}

/** Probabilistic and deflated Sharpe ratio with everything that went into them. */
function Inference({ report }: { report: ValidationReport }) {
  const optimised = report.mode === 'optimise'
  return (
    <section className="flex flex-col gap-3">
      <p className={HEADING}>
        {optimised ? 'Statistics of the track' : 'Statistics of the full period'}
      </p>
      <MetricGrid
        columns={4}
        metrics={[
          {
            label: 'PSR',
            value: probability(report.psr),
            format: 'raw',
            hint: 'Probability that the true Sharpe is above 0',
          },
          {
            label: 'DSR',
            value: probability(report.dsr),
            format: 'raw',
            hint: 'Probability that the true Sharpe is above the hurdle',
          },
          {
            label: 'DSR HURDLE',
            value: sharpe(report.sr_benchmark),
            format: 'raw',
            hint: 'Sharpe a year expected from the best of the counted trials without any skill',
          },
          {
            label: 'TRIALS COUNTED',
            value: report.n_trials,
            format: 'integer',
            tone: 'neutral',
            hint: optimised
              ? 'Walk-forward setups recorded for this asset and strategy, this one included'
              : 'Different configurations recorded for this asset and strategy',
          },
        ]}
      />
      <p className={LINE}>DSR method: {dsrMethodText(report.dsr_method)}</p>
      <p className={LINE}>Standard error: {standardErrorText(report.sharpe_se_method)}</p>
    </section>
  )
}

/** Every grid point with the number of folds that chose it. */
function GridTable({ report }: { report: ValidationReport }) {
  const points =
    report.parameter_stability && report.parameter_stability.length > 0
      ? report.parameter_stability
      : (report.grid ?? []).map((parameters) => ({ parameters, n_folds: null }))
  if (points.length === 0) return null
  return (
    <section className="flex flex-col gap-3">
      <p className={HEADING}>Grid: {points.length} points</p>
      <div className="overflow-hidden rounded border border-border-default">
        <table aria-label="Grid points" className="w-full border-collapse text-sm">
          <thead className="bg-bg-raised">
            <tr>
              <th
                scope="col"
                className="px-3 py-2 text-left text-xs font-medium text-text-secondary"
              >
                Parameters
              </th>
              <th
                scope="col"
                className="px-3 py-2 text-left text-xs font-medium text-text-secondary"
              >
                Folds that chose it
              </th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border-default font-mono text-xs">
            {points.map((point) => (
              <tr key={JSON.stringify(point.parameters)}>
                <td className="px-3 py-2 text-text-primary">{parameterText(point.parameters)}</td>
                <td className="px-3 py-2 text-text-primary">{point.n_folds ?? NOT_RECORDED}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  )
}

function foldCount(report: ValidationReport): string {
  const requested = report.n_folds_requested ?? report.n_splits
  return report.n_folds_valid == null
    ? `Valid folds: ${NOT_RECORDED}`
    : `Valid folds: ${report.n_folds_valid} of ${requested}`
}

export function ValidationReportView({ report }: { report: ValidationReport }) {
  const optimised = report.mode === 'optimise'
  const noTrack = report.status === 'no_track'
  const noValidFold = report.n_folds_valid === 0
  const names = windowNames(report)

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-col gap-1">
        <p className="text-sm font-medium text-text-primary">{MODE_LABEL[report.mode]}</p>
        <p className={LINE}>{foldCount(report)}</p>
        {executionLines(report.execution).map((line) => (
          <p key={line} className={LINE}>
            {line}
          </p>
        ))}
      </div>

      {noTrack ? (
        <p role="status" className="text-sm text-warn">
          No test track: no fold could choose parameters, so there is no result to show. The reasons
          are in the table below.
        </p>
      ) : (
        noValidFold && (
          <p role="status" className="text-sm text-warn">
            None of the {report.n_folds_requested ?? report.n_splits} folds is valid, so the folds
            support no conclusion. The reasons are in the table below.
          </p>
        )
      )}

      {!noTrack && (
        <>
          {optimised ? <TrackResult report={report} /> : <StabilityResult report={report} />}
          <Inference report={report} />
        </>
      )}

      <section className="flex flex-col gap-3">
        <p className={HEADING}>Folds</p>
        {report.median_oos_is_sharpe_ratio != null && (
          <p className={LINE}>
            Median test/train Sharpe: {sharpe(report.median_oos_is_sharpe_ratio)}
          </p>
        )}
        {!noTrack && (
          <WalkForwardChart
            title={optimised ? undefined : 'Sharpe by window'}
            names={{ train: `${names.train} Sharpe`, test: `${names.test} Sharpe` }}
            folds={report.folds.map((f) => ({
              fold: f.split.fold_idx,
              is_sharpe: f.train_sharpe,
              oos_sharpe: f.test_sharpe,
            }))}
          />
        )}
        <ValidationFoldTable report={report} />
      </section>

      {optimised && <GridTable report={report} />}
    </div>
  )
}
