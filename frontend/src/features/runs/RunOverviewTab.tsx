/**
 * RunOverviewTab — primary/secondary metrics, equity curve, rolling performance.
 * Every figure and series comes from the server; nothing is computed here.
 */
import { useRunDetail, useRunSeries } from '@/api/hooks'
import { EquityCurveChart } from '@/components/charts/EquityCurveChart'
import { RollingMetricChart } from '@/components/charts/RollingMetricChart'
import { MetricGrid } from '@/components/data/MetricGrid'
import { LoadingSkeleton } from '@/components/layout/LoadingSkeleton'
import { ReturnBasisNote } from '@/components/layout/ReturnBasisNote'
import { RunRecordPanel } from '@/features/runs/RunRecordPanel'
import type { components } from '@/api/schema'

type ColumnarSeries = components['schemas']['ColumnarSeries']

const EMPTY_SERIES: ColumnarSeries = { index: [], columns: { value: [] } }

interface RunOverviewTabProps {
  runId: string
}

export function RunOverviewTab({ runId }: RunOverviewTabProps) {
  const runQuery = useRunDetail(runId)
  const equityQuery = useRunSeries(runId, 'equity_curve')
  const drawdownQuery = useRunSeries(runId, 'rolling_drawdown')
  const sharpeQuery = useRunSeries(runId, 'rolling_sharpe_63')

  const metrics = runQuery.data?.metrics

  return (
    <div className="flex flex-col gap-6">
      {/* Section 1 — Primary metrics */}
      {runQuery.isLoading ? (
        <LoadingSkeleton variant="metric-grid" columns={3} />
      ) : (
        <MetricGrid
          columns={3}
          metrics={[
            { label: 'SHARPE', value: metrics?.['sharpe'], format: 'ratio', tone: 'neutral' },
            { label: 'SORTINO', value: metrics?.['sortino'], format: 'ratio', tone: 'neutral' },
            { label: 'CALMAR', value: metrics?.['calmar'], format: 'ratio', tone: 'neutral' },
            {
              label: 'MAX DD',
              value: metrics?.['max_drawdown'],
              format: 'drawdown',
              tone: 'auto',
            },
            {
              label: 'TOTAL RETURN',
              value: metrics?.['total_return'],
              format: 'percent',
              tone: 'auto',
            },
            { label: 'CAGR', value: metrics?.['cagr'], format: 'percent', tone: 'auto' },
          ]}
        />
      )}

      <ReturnBasisNote />
      {runQuery.data && <RunRecordPanel run={runQuery.data} />}

      {/* Section 2 — Equity curve */}
      {equityQuery.isLoading ? (
        <LoadingSkeleton variant="chart" />
      ) : (
        <EquityCurveChart
          equity={equityQuery.data?.data ?? EMPTY_SERIES}
          drawdown={drawdownQuery.data?.data}
          baseline={metrics?.['initial_capital'] ?? undefined}
          height={380}
          title="Equity Curve + Drawdown"
          syncGroup="run-detail"
          loading={equityQuery.isLoading}
          error={equityQuery.error ?? null}
        />
      )}

      {/* Section 3 — Secondary metrics */}
      {runQuery.isLoading ? (
        <LoadingSkeleton variant="metric-grid" columns={4} />
      ) : (
        <MetricGrid
          columns={4}
          metrics={[
            { label: 'WIN RATE', value: metrics?.['win_rate'], format: 'percent', tone: 'neutral' },
            {
              label: 'PROFIT FACTOR',
              value: metrics?.['profit_factor'],
              format: 'ratio',
              tone: 'neutral',
              hint: 'Not defined without a losing trade',
            },
            {
              label: 'AVG TRADE',
              value: metrics?.['avg_trade_duration_bars'],
              format: 'bars',
              tone: 'neutral',
            },
            {
              label: 'TURNOVER',
              value: metrics?.['turnover'],
              format: 'percent',
              tone: 'neutral',
            },
            { label: 'AVG WIN', value: metrics?.['avg_win'], format: 'compactUsd', tone: 'auto' },
            {
              label: 'AVG LOSS',
              value: metrics?.['avg_loss'],
              format: 'compactUsd',
              tone: 'auto',
            },
            {
              label: 'LARGEST WIN',
              value: metrics?.['largest_win'],
              format: 'compactUsd',
              tone: 'auto',
            },
            {
              label: 'LARGEST LOSS',
              value: metrics?.['largest_loss'],
              format: 'compactUsd',
              tone: 'auto',
            },
          ]}
        />
      )}

      {/* Section 4 — Rolling performance */}
      {sharpeQuery.isLoading || drawdownQuery.isLoading ? (
        <LoadingSkeleton variant="chart" />
      ) : (
        <RollingMetricChart
          sharpe={sharpeQuery.data?.data ?? EMPTY_SERIES}
          drawdown={drawdownQuery.data?.data ?? EMPTY_SERIES}
          title="Sharpe over 63 days and Drawdown"
          height={250}
          error={sharpeQuery.error ?? drawdownQuery.error}
        />
      )}
    </div>
  )
}
