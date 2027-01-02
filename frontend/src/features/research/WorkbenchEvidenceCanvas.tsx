import { useAssetOhlcv } from '@/api/hooks/useAssetOhlcv'
import { useRollingIC } from '@/api/hooks'
import { EmptyState } from '@/components/layout/EmptyState'
import { SignalOverlayChart } from '@/components/charts/SignalOverlayChart'
import { RegimeContextChip } from '@/features/intelligence/RegimeContextChip'
import { ICDecayChart } from '@/components/charts/ICDecayChart'
import { ICRollingChart } from '@/components/charts/ICRollingChart'
import { BlockIcirStat } from '@/components/data/BlockIcirStat'
import { IcStat } from '@/components/data/IcStat'
import { MetricStat } from '@/components/data/MetricStat'
import { FeatureSpecTable } from '@/components/data/FeatureSpecTable'
import { AdfTable } from '@/features/research/AdfTable'
import { evaluatedPeriod, validCurveText } from '@/lib/evidence'
import type { components } from '@/api/schema'
type FeatureComputeResponse = components['schemas']['FeatureComputeResponse']
type SignalGenerateResponse = components['schemas']['SignalGenerateResponse']
type SignalEvaluateResponse = components['schemas']['SignalEvaluateResponse']
type FeatureSpecRequest = components['schemas']['FeatureSpecRequest']
type ColumnarSeries = components['schemas']['ColumnarSeries']

export interface WorkbenchEvaluationResult {
  features: FeatureComputeResponse
  signal: SignalGenerateResponse
  evaluation: SignalEvaluateResponse
  evaluatedAt: string
}

interface WorkbenchEvidenceCanvasProps {
  asset: string
  strategy: string
  params: Record<string, unknown>
  featureSpecs: FeatureSpecRequest[]
  fromDate: string
  toDate: string
  lastEvaluatedConfigHash: string | null
  evaluationResult: WorkbenchEvaluationResult | null
  evaluating?: boolean
}

const EMPTY_SERIES: ColumnarSeries = { index: [], columns: {} }

/**
 * Evidence canvas for the Research Workbench.
 *
 * Rolling IC: useRollingIC → RollingICResponse.data (columns.rolling_ic)
 * adapted to ICRollingChart's ColumnarSeries (columns.value).
 */
export function WorkbenchEvidenceCanvas({
  asset,
  strategy,
  params,
  featureSpecs: _featureSpecs,
  fromDate,
  toDate,
  lastEvaluatedConfigHash: _lastEvaluatedConfigHash,
  evaluationResult,
  evaluating: _evaluating,
}: WorkbenchEvidenceCanvasProps) {
  const { data: ohlcv, isLoading: ohlcvLoading } = useAssetOhlcv(asset, {
    from_date: fromDate,
    to_date: toDate,
    downsample: 'view',
  })

  const enabled = !!evaluationResult && !!asset && !!strategy
  const { data: rollingIcData, isLoading: rollingIcLoading } = useRollingIC(
    enabled ? asset : null,
    enabled ? strategy : null,
    enabled ? params : null,
    enabled ? { from_date: fromDate, to_date: toDate } : null
  )

  if (!evaluationResult) {
    return (
      <EmptyState
        title="Evaluate to see results"
        body="Assemble features and a signal, then click Evaluate. Evaluation must precede backtesting."
      />
    )
  }

  const {
    evaluation: evalData,
    adf_table: adfTable,
    carry_chain: carryChain,
  } = evaluationResult.evaluation

  const priceSeries = ohlcv?.data
  const hasPriceOhlcv = !!(
    priceSeries?.index?.length &&
    priceSeries.columns &&
    'open' in priceSeries.columns &&
    'high' in priceSeries.columns &&
    'low' in priceSeries.columns &&
    'close' in priceSeries.columns
  )

  // RollingICResponse.data.columns.rolling_ic → ICRollingChart ic.columns.value
  const icSeries: ColumnarSeries = rollingIcData?.data
    ? {
        index: rollingIcData.data.index,
        columns: { value: rollingIcData.data.columns.rolling_ic ?? [] },
      }
    : EMPTY_SERIES

  return (
    <div className="relative min-h-full">
      <div>
        <div className="flex flex-col gap-3">
          <RegimeContextChip asset={asset} compact={false} />
          <SignalOverlayChart
            ohlcv={hasPriceOhlcv && priceSeries ? priceSeries : EMPTY_SERIES}
            raw={evaluationResult.signal.raw_signal}
            position={evaluationResult.signal.position_signal}
            title={`Signal — ${asset} · ${strategy}`}
            syncGroup="workbench"
            loading={ohlcvLoading}
            asset={asset}
          />

          <div className="flex flex-col gap-4">
            <div className="grid w-full grid-cols-5 gap-4">
              <IcStat evaluation={evalData} />
              <MetricStat label="RANK IC" value={evalData.rank_ic} format="ic" tone="neutral" />
              <BlockIcirStat evaluation={evalData} />
              <MetricStat label="TURNOVER" value={evalData.turnover} format="percent" />
              <MetricStat
                label="SIGNAL BARS"
                value={evalData.evaluation_window}
                format="integer"
                tone="neutral"
                hint="Bars of the window on which the signal has a value"
              />
            </div>
            <p className="font-mono text-xs text-text-secondary">
              Evaluated on {evaluatedPeriod(evalData)}
              {carryChain && `; ${validCurveText(carryChain)}`}
            </p>
            {adfTable && <AdfTable rows={adfTable} />}
            <ICDecayChart decay={evalData.decay} height={220} title="IC Decay" />
            <ICRollingChart
              ic={icSeries}
              window={rollingIcData?.window ?? 63}
              standardError={rollingIcData?.ic_se}
              title="Rolling IC"
              height={220}
              loading={rollingIcLoading}
            />
          </div>

          <FeatureSpecTable specs={evaluationResult.features.specs} className="w-full" />
        </div>
      </div>
    </div>
  )
}
